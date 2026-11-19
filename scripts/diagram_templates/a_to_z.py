# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""The A-to-Z factory diagram (README hero image): sections A..K with live status badges."""

from __future__ import annotations

from .svgkit import Canvas

NAME = "a-to-z"
TITLE = "Agent Factory, A to Z: from one request to one proven, merged change, on any agent CLI"
SLOTS = ("A", "B", "C", "D-runtimes", "D-groups", "D-skills", "E", "E-council", "F", "G", "H", "I", "J", "K")

TOP = 56


def render(ctx) -> str:
    c = Canvas(
        1400,
        1170,
        title=TITLE,
        desc="Setup, intake, routing, team assembly, ticket lifecycle, safety rules, "
        "landing gate, state, orchestrator, optional Mahmoud OS connector and quality, each with its status.",
    )
    t = c.text
    t(20, 26, "h2", TITLE)
    t(
        20,
        45,
        "sub",
        "saidtech-forge/agent-factory · CLI forge · proprietary, © Mahmoud Said Hassan · AI does the "
        "judgement work; plain code controls the flow, the checks and every merge",
    )
    c.raw(f'<g transform="translate(0,{TOP})">')
    _row1(c, ctx)
    _lifecycle(c, ctx)
    _row3(c, ctx)
    _orchestrator(c, ctx)
    _row5(c, ctx)
    _legend(c)
    c.raw("</g>")
    return c.finish()


def _row1(c: Canvas, ctx) -> None:
    t = c.text
    a = ctx.status("A")
    c.box(20, 20, 325, 160, "box", a)
    t(34, 42, "L", "A")
    t(54, 42, "t", "Install and set up a project")
    c.badge(335, 29, 16, a)
    for y, cls, line in (
        (64, "s", "uv tool install agent-factory  → one tool, any repo"),
        (82, "s", "forge init: .forge/config.toml, GitHub labels,"),
        (96, "s", "Claude Code / OpenCode command wrappers"),
        (114, "s", "forge doctor: git, gh auth, base branch, every"),
        (128, "s", "agent CLI and version, config, Windows shell"),
        (146, "s", "--run-checks runs your tests on a clean copy"),
        (168, "xs", "sandbox result: 15 pass · 0 warn · 0 fail"),
    ):
        t(34, y, cls, line)
    c.path("M345 100 L363 100", arrow="a")

    b = ctx.status("B")
    c.box(365, 20, 325, 160, "box", b)
    t(379, 42, "L", "B")
    t(399, 42, "t", "Work comes in")
    c.badge(680, 29, 16, b)
    for x, y, title, sub in (
        (379, 54, "GitHub issue", 'label "forge" admits it'),
        (531, 54, "Task registry", "forge import JSON / CSV"),
        (379, 100, "Ad-hoc", 'forge add "title"'),
        (531, 100, "You", "answer · feedback · decline"),
    ):
        c.rect(x, y, 146, 40, rx=7, cls="src")
        t(x + 10, y + 17, "t", title)
        t(x + 10, y + 32, "xs", sub)
    t(379, 158, "xs", "Imports are idempotent (hidden task-id marker).")
    t(379, 171, "xs", "Request text reaches agents only as fenced, untrusted data.")
    c.path("M690 100 L708 100", arrow="a")

    jev = ctx.status("C")
    c.box(710, 20, 325, 160, "box", jev)
    t(724, 42, "L", "C")
    t(744, 42, "t", "JEV: rule-based decisions")
    t(744, 57, "t", "(no LLM unless no rule matches)", extra=' style="font-size:11px"')
    c.badge(1025, 29, 16, jev)
    for y, cls, line in (
        (75, "s", "Deterministic rules decide every small choice with zero"),
        (89, "s", "LLM calls; a constrained LLM call only when no rule can."),
        (105, "xs", "• route template · model tier per role · budget"),
        (118, "xs", "• review panel · Council needed or not + roster"),
        (131, "xs", "• skills per step · group member fallback"),
        (144, "xs", "• ask vs proceed · retry vs escalate · WAIT backoff"),
        (160, "xs", "Can only add scrutiny, never skip a step."),
        (172, "xs", "Budget caps: $3 ticket · $25 run · $50 day"),
    ):
        t(724, y, cls, line)
    # Dashed links to the places JEV decides: the team (D), the review panel and sign-off / Council (E).
    c.path("M1035 150 L1053 150", "jev", arrow="a")
    c.path("M758 180 L758 246", "jev", arrow="a")
    c.path("M920 180 L920 246", "jev", arrow="a")
    t(764, 202, "xs", "JEV picks the panel", extra=' style="fill:#0369a1"')
    t(926, 202, "xs", "JEV: signer or Council + roster", extra=' style="fill:#0369a1"')
    c.path("M1035 100 L1053 100", arrow="a")

    c.rect(1055, 20, 325, 160, rx=10, cls="box")
    t(1069, 42, "L", "D")
    t(1089, 42, "t", "Assemble the team for each step")
    for slot, y, title, title_w, note, line in (
        (
            "D-runtimes",
            52,
            "Runtimes",
            67,
            "cost and tokens captured",
            "Claude · Codex · Hermes · OpenCode · your own CLI",
        ),
        (
            "D-groups",
            94,
            "Agent groups",
            91,
            "runtime + model + profile",
            "priority / round-robin / cheapest · fallback",
        ),
        (
            "D-skills",
            136,
            "Skill search",
            86,
            "project + user skill folders",
            "ranked by code; picks recorded per attempt",
        ),
    ):
        st = ctx.status(slot)
        c.box(1069, y, 297, 38, "agent", st, rx=7)
        t(1079, y + 16, "t", title)
        t(1079 + title_w, y + 16, "xs", note)
        t(1079, y + 30, "xs", line)
        c.badge(1361, y + 4, 14, st, text=st.badge(with_tasks=False), size=8.5)
        if st.tasks:
            t(1361, y + 30, "xs", st.tasks, anchor="end")

    c.path("M700 182 L700 206", arrow="a")
    t(694, 198, "xs", "every ticket runs this lifecycle; the route and team decide who does each step", anchor="end")


def _lifecycle(c: Canvas, ctx) -> None:
    t = c.text
    c.rect(20, 210, 1360, 270, rx=12, cls="box")
    t(34, 232, "L", "E")
    t(54, 232, "t", "Ticket lifecycle, one isolated worktree and branch per ticket")
    e = ctx.status("E")
    c.badge(1370, 219, 16, e, text=e.badge(labelled=True))
    for x in (180, 342, 504, 666, 828, 990, 1152):
        c.path(f"M{x} 295 L{x + 20} 295", arrow="a")
    steps = (
        (
            40,
            "agent",
            "1 Triage",
            "read-only",
            ("ACCEPT · ASK · DECLINE", "sets risk and surfaces", "by blast radius, undo cost"),
        ),
        (202, "agent", "2 Plan", "read-only", ("testable acceptance", "criteria, files, risks")),
        (
            364,
            "agent",
            "3 Implement",
            "writes the worktree",
            ("code + tests together", "BLOCKED after 2 tries", "at the same error"),
        ),
        (
            526,
            "det",
            "4 Verify",
            "plain code",
            ("your checks, taken from", "the base branch", "protected paths enforced"),
        ),
        (
            688,
            "agent",
            "5 Review panel",
            "parallel, read-only",
            ("correctness always", "+ tests, security, UX", "by risk and surface"),
        ),
        (
            850,
            "agent",
            "6 Sign-off",
            "low/medium: 1 signer",
            ("high risk: the Council", "signer differs from", "implementer's model"),
        ),
        (1012, "det", "7 Land", "plain code", ("see G: 5 conditions", "pending → WAIT, retry", "at next_check_at")),
    )
    for x, cls, title, sub, lines in steps:
        extra = ' style="stroke-width:2.4"' if title == "6 Sign-off" else ""
        c.rect(x, 248, 140, 94, rx=8, cls=cls, extra=extra)
        t(x + 10, 267, "t", title)
        t(x + 10, 283, "s", sub)
        for i, line in enumerate(lines):
            t(x + 10, 299 + 13 * i, "xs", line)
    c.rect(1174, 248, 190, 94, rx=8, cls="term")
    t(1184, 267, "t", "Landed")
    t(1184, 283, "s", "PR merged, issue closed")
    for i, line in enumerate(
        ("full audit trail and cost", "proof: a Codex-run ticket was", "merged by forge on the sandbox")
    ):
        t(1184, 299 + 13 * i, "xs", line)

    red = ' style="fill:#f43f5e"'
    c.path("M596 342 L596 356 L454 356 L454 344", "redl", arrow="r")
    t(470, 368, "xs", "verify FAIL", extra=red)
    c.path("M758 342 L758 378 L434 378 L434 344", "redl", arrow="r")
    t(600, 374, "xs", "CHANGES", extra=red)
    c.path("M1082 342 L1082 398 L414 398 L414 344", "redl", arrow="r")
    t(1092, 394, "xs", "CI red / review-bot findings", extra=red)
    t(540, 410, "xs", "max 3 implement cycles, then needs-owner")

    c.path("M100 342 L100 420", "ln dash", arrow="a")
    t(106, 400, "xs", "ASK")
    c.rect(40, 422, 200, 46, rx=8, cls="wait")
    t(52, 441, "t", "needs-input")
    t(52, 457, "xs", "questions posted; your answer → triage")
    c.rect(430, 422, 390, 46, rx=8, cls="wait")
    t(442, 441, "t", "needs-owner")
    t(442, 457, "xs", "max cycles · ESCALATE · stalled twice · WAIT timeout · over budget")
    council = ctx.status("E-council")
    c.box(850, 422, 300, 46, "agent", council, rx=8)
    t(862, 441, "t", "Council (high risk)")
    t(862, 457, "xs", "persona seats by topic · scoped vetoes · 2/3 tally")
    c.badge(1141, 426, 14, council, size=8.5)
    c.rect(1174, 422, 190, 46, rx=8, cls="term")
    t(1186, 441, "t", "declined")
    t(1186, 457, "xs", "by triage or by you, reason kept")


def _row3(c: Canvas, ctx) -> None:
    t = c.text
    f = ctx.status("F")
    c.box(20, 500, 440, 250, "box", f)
    t(34, 522, "L", "F")
    t(54, 522, "t", "Safety rules that hold in every step")
    c.badge(450, 509, 16, f)
    for y, cls, line in (
        (546, "t", "Read-only steps are enforced twice"),
        (561, "s", "tool limits (Codex read-only sandbox, Claude without write"),
        (575, "s", "tools, no user MCP servers) + a git snapshot before and after"),
        (597, "t", "Untrusted input"),
        (612, "s", "request text sits in a block fenced with a random tag,"),
        (626, "s", "so it cannot close the block and pose as instructions"),
        (648, "t", "Checks cannot be weakened by the ticket"),
        (663, "s", "verify commands come from the base branch; editing"),
        (677, "s", ".forge/ or other protected paths fails the gate"),
        (699, "t", "No runaway agents"),
        (714, "s", "timeouts kill the whole process tree · bad output retried"),
        (728, "s", "once · budget and cycle caps · builders hold no GitHub token"),
    ):
        t(34, y, cls, line)

    g = ctx.status("G")
    c.box(480, 500, 420, 250, "det", g)
    t(494, 522, "L", "G")
    t(514, 522, "t", "Landing gate, plain code on the PR's head")
    c.badge(890, 509, 16, g)
    for y, cls, line in (
        (550, "s", "1  normal merge of the base branch, then verify again"),
        (572, "s", "2  every required CI check green (pending → WAIT)"),
        (594, "s", "3  zero unresolved review threads"),
        (616, "s", "4  review bot (e.g. Codex) clean on this exact commit"),
        (638, "s", "5  gh pr merge --match-head-commit (no race)"),
        (668, "t", "Never"),
        (684, "s", "rebase · force-push · admin override · skipped checks"),
        (708, "t", "You stay in control"),
        (724, "s", "land.auto = false by default → forge waits for your merge"),
        (738, "xs", "Failing CI or bot findings send the ticket back to implement."),
    ):
        t(494, y, cls, line)

    h = ctx.status("H")
    c.box(920, 500, 460, 250, "box", h)
    t(934, 522, "L", "H")
    t(954, 522, "t", "State, evidence and visibility")
    c.badge(1370, 509, 16, h)
    c.rect(934, 534, 210, 112, rx=8, cls="agent", extra=' style="fill:#f5f2fe"')
    t(946, 553, "t", "SQLite, one file per repo")
    for y, line in (
        (570, "tickets: phase, cycle, risk, route"),
        (584, "events: append-only audit log"),
        (598, "attempts: runtime, model, tokens,"),
        (610, "cost, duration, skills used"),
        (624, "locks: one runner per repo"),
        (638, "every move checked by one table"),
    ):
        t(946, y, "xs", line)
    c.rect(1156, 534, 210, 112, rx=8, cls="chip")
    t(1168, 553, "t", "Artifacts per ticket")
    for y, line in (
        (570, "source · triage · plan"),
        (584, "build-N · verify-N (+ logs)"),
        (598, "review-N-<role> · signoff"),
        (610, "council-N-<role> · land"),
        (624, "answers and feedback"),
        (638, "readable Markdown files"),
    ):
        t(1168, y, "xs", line)
    t(934, 670, "t", "See it")
    t(934, 686, "s", "forge status / show --json · forge board: local dashboard")
    t(934, 700, "s", "by phase with cycles, verdicts, runtime, model, cost")
    t(934, 722, "t", "Act on it")
    t(934, 738, "s", "forge answer · feedback · retry · decline · land")


def _orchestrator(c: Canvas, ctx) -> None:
    i = ctx.status("I")
    c.box(20, 770, 1360, 96, "orch", i, rx=12)
    c.text(34, 792, "L", "I")
    c.text(
        54,
        792,
        "t",
        "forge run: the orchestrator. Plain code, no AI in the control loop. Runs from a terminal, cron, Hermes or CI",
    )
    c.badge(1370, 779, 16, i)
    for x, y, w, label in (
        (34, 806, 150, "lock + heartbeat"),
        (192, 806, 150, "doctor preflight"),
        (350, 806, 170, "K tickets in parallel"),
        (528, 806, 190, "reviewers in parallel"),
        (726, 806, 200, "WAIT → resume at next_check_at"),
        (934, 806, 200, "stalled agent → kill, retry once"),
        (1142, 806, 224, "exit 0 done · 1 error · 2 setup · 3 waiting"),
        (34, 836, 260, "crash → restart continues from SQLite"),
        (302, 836, 250, "Ctrl-C finishes the current step"),
        (560, 836, 300, "worktree creation, pushes and merges take turns"),
        (868, 836, 300, "builders never commit .git; forge commits for them"),
    ):
        c.rect(x, y, w, 22, rx=11, cls="chip")
        c.text(x + 12, y + 15, "s", label)


def _row5(c: Canvas, ctx) -> None:
    t = c.text
    j = ctx.status("J")
    c.box(20, 886, 660, 140, "box", j)
    t(34, 908, "L", "J")
    t(54, 908, "t", "Optional Mahmoud OS connector")
    c.badge(670, 895, 16, j)
    for y, cls, line in (
        (930, "s", "Off by default; forge works fully without it. When on, it can use Mahmoud OS for:"),
        (948, "s", "• Council decisions and approvals (approve / deny resumes or declines a forge ticket)"),
        (964, "s", "• allowance reservations for budgets  • project and task context"),
        (984, "s", "Signs in with a scoped, expiring service token read from the environment, never stored."),
        (1000, "s", "Any failure falls back to forge's built-in versions."),
        (1016, "xs", "Waits for the new Mahmoud OS service-token task."),
    ):
        t(34, y, cls, line)

    k = ctx.status("K")
    c.box(700, 886, 680, 140, "box", k)
    t(714, 908, "L", "K")
    t(734, 908, "t", "Quality and ownership of the factory itself")
    c.badge(1370, 895, 16, k)
    for y, cls, line in (
        (932, "s", "CI on every PR: tests on Linux, Windows, macOS × Python 3.11/3.12 · ruff · Semgrep · Bandit"),
        (948, "s", "Trivy · TruffleHog · pip-audit · PR size and commit checks · actions pinned to commit SHAs"),
        (968, "s", "Release: tag v* builds wheel + sdist with a changelog · diagrams regenerated and checked in CI"),
        (988, "s", "Clean-room: written from the owner's own spec and charter; independent similarity audit"),
        (1004, "s", plan_line(ctx)),
        (1020, "xs", next_line(ctx)),
    ):
        t(714, y, cls, line)


def plan_line(ctx) -> str:
    done, total = ctx.plan_progress()
    planned = sorted(
        (part for part, _ in ctx.parts if part.plan_tasks), key=lambda part: ctx.plan_tasks.index(part.plan_tasks[0])
    )
    phases = " · ".join(f"{part.short} {len(part.done_tasks)}/{len(part.plan_tasks)}" for part in planned)
    return f"Plan: {done}/{total} tasks done · {phases}"


def next_line(ctx) -> str:
    in_pr: dict[int, list[str]] = {}
    to_build: list[str] = []
    for part, st in ctx.parts:
        if st.key == "pr":
            in_pr.setdefault(part.pr, []).append(part.short)
        elif st.key != "available":
            to_build.append(part.short)
    segments = [f"merge PR #{n} ({', '.join(names)})" for n, names in sorted(in_pr.items())]
    if to_build:
        segments.append("build " + ", ".join(to_build))
    return "Next: " + "; ".join(segments) if segments else "Every part is available on main."


def _legend(c: Canvas) -> None:
    c.raw('<g transform="translate(20,1046)">')
    for x, cls, label in (
        (0, "agent", "AI agent step"),
        (110, "det", "plain code"),
        (210, "wait", "goes to you"),
        (310, "term", "finished"),
        (400, "des", "designed, not built yet"),
    ):
        c.rect(x, 0, 14, 10, rx=2, cls=cls)
        c.text(x + 20, 9, "xs", label)
    c.path("M540 5 L570 5", "redl")
    c.text(576, 9, "xs", "back to implement")
    c.path("M680 5 L710 5", "jev")
    c.text(716, 9, "xs", "JEV decides this by rules")
    c.status_legend(0, 20, step=165)
    c.text(
        0,
        46,
        "xs",
        "Badges are computed by scripts/render_factory_diagram.py from docs/assets/factory-status.toml "
        "and the files present on the branch; the PR that finishes a part updates the file and re-renders.",
    )
    c.raw("</g>")

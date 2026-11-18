# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""The architecture overview: work sources, orchestrator, lifecycle, runtimes, landing gate, state, with status."""

from __future__ import annotations

from .svgkit import Canvas

NAME = "overview"
TITLE = "Agent Factory: one issue in, one proven merge out, on any agent CLI"
SLOTS = (
    "sources",
    "orchestrator",
    "lifecycle",
    "agent-steps",
    "verify",
    "land",
    "states",
    "runtimes",
    "landing",
    "state",
    "ops",
)

TOP = 56


def render(ctx) -> str:
    c = Canvas(
        1200,
        1000,
        title=TITLE,
        s=10,
        xs=9,
        desc="Work sources feed a deterministic orchestrator that drives each ticket through seven steps on "
        "any agent CLI, merges only through a deterministic landing gate and records state and evidence.",
    )
    c.text(20, 26, "h2", TITLE)
    c.text(
        20,
        45,
        "sub",
        "saidtech-forge/agent-factory · CLI forge · proprietary, clean-room · AI does the "
        "judgement, deterministic code decides what merges",
    )
    c.raw(f'<g transform="translate(0,{TOP})">')
    _sources_and_orchestrator(c, ctx)
    _pipeline(c, ctx)
    _panels(c, ctx)
    _bottom(c, ctx)
    c.raw("</g>")
    return c.finish()


def _sources_and_orchestrator(c: Canvas, ctx) -> None:
    t = c.text
    src = ctx.status("sources")
    t(20, 28, "hd", "WORK IN")
    c.badge(220, 17, 14, src, size=8.5)
    for y, title, sub in (
        (40, "GitHub issues", 'label "forge" = trust boundary'),
        (100, "Task registry", "forge import · JSON/CSV · idempotent"),
        (160, "Ad-hoc request", 'forge add "title" --body-file'),
        (220, "Owner", "answer · feedback · decline · retry"),
    ):
        c.box(20, y, 200, 50, "src", src, rx=8)
        t(32, y + 21, "t", title)
        t(32, y + 38, "s", sub)
    c.path("M220 165 L248 193", arrow="a")
    t(20, 290, "xs", "Request text is always passed to agents")
    t(20, 302, "xs", "as quoted, untrusted data, never instructions.")

    orch = ctx.status("orchestrator")
    t(250, 28, "hd", "FORGE RUN: DETERMINISTIC ORCHESTRATOR (NO AI IN THE CONTROL LOOP)")
    c.badge(1180, 17, 14, orch, size=8.5)
    c.box(250, 40, 930, 74, "orch", orch)
    for x, y, w, label in (
        (262, 52, 140, "1 run lock + heartbeat"),
        (410, 52, 122, "doctor preflight"),
        (540, 52, 150, "K tickets in parallel"),
        (698, 52, 160, "review panel in parallel"),
        (866, 52, 150, "WAIT → next_check_at"),
        (1024, 52, 146, "exit 0 · 1 · 2 · 3"),
        (262, 82, 230, "stall → kill process tree → retry once"),
        (500, 82, 250, "crash → restart resumes from SQLite state"),
        (758, 82, 200, "Ctrl-C finishes the step safely"),
        (966, 82, 204, "cron · Hermes · CI · terminal"),
    ):
        c.rect(x, y, w, 22, rx=11, cls="chip")
        t(x + 10, y + 15, "s", label)


def _pipeline(c: Canvas, ctx) -> None:
    t = c.text
    life = ctx.status("lifecycle")
    t(250, 140, "hd", "TICKET LIFECYCLE: EVERY MOVE VALIDATED BY ONE TRANSITION TABLE")
    c.badge(1180, 129, 14, life, text=life.badge(labelled=True), size=8.5)
    for x in (354, 472, 590, 708, 826, 944, 1062):
        c.path(f"M{x} 193 L{x + 12} 193", arrow="a")
    steps = (
        (
            250,
            "agent-steps",
            "agent",
            "1 triage",
            "triager",
            ("ACCEPT·ASK·DECLINE", "sets risk + surfaces", "may narrow scope"),
        ),
        (368, "agent-steps", "agent", "2 plan", "planner", ("acceptance criteria", "each one testable")),
        (
            486,
            "agent-steps",
            "agent",
            "3 implement",
            "implementer",
            ("ONLY write role", "own worktree", "forge/<ticket>"),
        ),
        (604, "verify", "det", "4 verify", "no AI", ("checks from BASE", "branch, not ticket", "protected paths")),
        (
            722,
            "agent-steps",
            "agent",
            "5 review",
            "panel ∥ all PASS",
            ("correctness", "+tests (med/high)", "+security · +UX"),
        ),
        (
            840,
            "agent-steps",
            "agent",
            "6 signoff",
            "signer",
            ("APPROVE·ESCALATE", "high risk: other", "runtime or model"),
        ),
        (958, "land", "det", "7 land", "no AI", ("all 5 conditions", "on current head", "else WAIT")),
        (1076, "states", "term", "landed", "PR merged", ("issue closed", "full audit trail")),
    )
    for x, slot, cls, title, sub, lines in steps:
        st = ctx.status(slot)
        c.box(x, 150, 104, 86, cls, st, rx=8)
        t(x + 10, 170, "t", title)
        t(x + 10, 186, "s", sub)
        for i, line in enumerate(lines):
            t(x + 10, 201 + 13 * i, "xs", line)
        c.dot(x + 95, 159, st)

    red = ' style="fill:#f43f5e"'
    c.path("M656 236 L656 258 L548 258 L548 238", "redl", arrow="r")
    t(566, 254, "xs", "verify FAIL + log", extra=red)
    c.path("M774 236 L774 274 L538 274 L538 238", "redl", arrow="r")
    t(666, 270, "xs", "review CHANGES", extra=red)
    c.path("M1010 236 L1010 290 L528 290 L528 238", "redl", arrow="r")
    t(790, 286, "xs", "land: CI failing / review-bot findings", extra=red)
    t(434, 312, "xs", "at most 3 implement→review cycles, then needs-owner")

    states = ctx.status("states")
    c.path("M302 236 L302 330", "ln dash", arrow="a")
    t(308, 318, "xs", "ASK")
    c.box(250, 332, 150, 46, "wait", states, rx=8)
    t(262, 352, "t", "needs-input")
    t(262, 368, "s", "questions on the issue")
    c.dot(391, 341, states)
    c.path("M400 355 L420 355 L420 246 L354 246", "ln dash", arrow="a")
    t(424, 340, "xs", "answer → triage / plan")
    c.box(540, 332, 330, 46, "wait", states, rx=8)
    t(552, 352, "t", "needs-owner")
    t(552, 368, "s", "max cycles · ESCALATE · 2nd stall · wait timeout · bad artifact twice")
    c.dot(861, 341, states)
    c.path("M700 310 L700 330", "ln dash", arrow="a")
    c.path("M870 355 L900 355", "ln dash", arrow="a")
    c.box(902, 332, 120, 46, "term", states, rx=8)
    t(914, 352, "t", "declined")
    t(914, 368, "s", "reason recorded")
    c.dot(1013, 341, states)
    t(908, 326, "xs", "from triage DECLINE or owner")


def _panels(c: Canvas, ctx) -> None:
    t = c.text
    rt = ctx.status("runtimes")
    t(20, 420, "hd", "ANY ROLE → ANY AGENT CLI (MIXED PER ROLE)")
    c.badge(580, 409, 14, rt, size=8.5)
    c.box(20, 430, 560, 250, "box", rt)
    for x, title, sub in (
        (34, "Claude", "Code CLI"),
        (142, "Codex", "CLI · sandbox"),
        (250, "Hermes", "your bot profiles"),
        (358, "OpenCode", "any provider"),
        (466, "Your CLI", "argv template"),
    ):
        c.box(x, 446, 100, 40, "agent", rt, rx=7)
        t(x + 10, 463, "t", title)
        t(x + 10, 478, "xs", sub)
    for y, cls, line in (
        (508, "t", "Read-only roles are enforced twice"),
        (524, "s", "① native sandbox / tool flags (codex -s read-only, claude without write tools)"),
        (539, "s", "② git snapshot before vs after: any change = violation, never retried"),
        (562, "t", "Agents answer, the tool writes"),
        (578, "s", "final message = artifact · verdict line validated · bad output → 1 retry"),
        (593, "s", "timeout → whole process tree killed (Windows + POSIX) · usage & cost recorded"),
        (616, "t", "Example mix in .forge/config.toml"),
        (632, "s", "triager, planner: claude · implementer: codex · reviewers: claude + codex"),
        (647, "s", "signer: hermes (solution-architect profile): a second opinion from a different model"),
        (661, "xs", "Builders never hold GitHub credentials: forge pushes the branch and opens the PR itself."),
        (674, "xs", "Each purple step runs on the runtime set in config."),
    ):
        t(34, y, cls, line)

    gate = ctx.status("landing")
    t(600, 420, "hd", "LANDING GATE: DETERMINISTIC")
    c.badge(852, 409, 14, gate, size=8.5)
    c.box(600, 430, 300, 250, "box", gate)
    for y, cls, line in (
        (456, "t", "Merges only when ALL hold on the PR head"),
        (482, "s", "1  normal merge of base + verify again"),
        (502, "s", "2  required checks green (pending → WAIT)"),
        (522, "s", "3  zero unresolved review threads"),
        (542, "s", "4  review bot (e.g. Codex) clean on THIS head"),
        (562, "s", "5  gh pr merge --match-head-commit"),
        (590, "t", "Never"),
        (606, "s", "rebase · force-push · admin override"),
        (621, "s", "a ticket weakening its own checks"),
        (646, "s", "land.auto = false → you press merge"),
    ):
        t(614, y, cls, line)
    c.path("M1045 236 L1045 398 L870 398 L870 428", arrow="a")

    state = ctx.status("state")
    t(920, 420, "hd", "STATE & EVIDENCE")
    c.badge(1125, 409, 14, state, size=8.5)
    c.box(920, 430, 260, 250, "box", state)
    c.rect(934, 446, 232, 96, rx=8, cls="agent", extra=' style="fill:#f5f2fe;stroke-width:1.2"')
    t(946, 466, "t", "SQLite (WAL, transactions)")
    for y, line in (
        (483, "tickets · phase · cycle · risk"),
        (498, "events: append-only audit log"),
        (513, "attempts: runtime·model·tokens·cost"),
        (528, "locks: one orchestrator per repo"),
    ):
        t(946, y, "s", line)
    t(946, 562, "t", "Artifacts per ticket")
    t(946, 578, "s", "source · triage · plan · build-N · verify-N")
    t(946, 593, "s", "review-N-* · signoff · land · feedback")
    t(946, 618, "t", "Worktree per ticket")
    t(946, 634, "s", "branch forge/<ticket>, isolated")
    t(946, 660, "s", "forge board → live local dashboard")
    c.path("M1180 77 L1192 77 L1192 410 L1150 410 L1150 428", "ln dash", arrow="a")


def _bottom(c: Canvas, ctx) -> None:
    t = c.text
    ops = ctx.status("ops")
    c.box(20, 704, 1160, 40, "orch", ops)
    t(34, 729, "t", "forge")
    t(
        80,
        729,
        "s",
        "init (labels, config, Claude/OpenCode commands) · doctor --run-checks · run · status · show · "
        "board · import · add · answer · feedback · decline · retry · land",
    )
    c.badge(1170, 716, 16, ops)

    c.raw('<g transform="translate(20,764)">')
    for x, cls, label in (
        (0, "agent", "AI agent step"),
        (110, "det", "deterministic code"),
        (240, "wait", "waits for a human"),
        (370, "term", "terminal"),
    ):
        c.rect(x, 0, 14, 10, rx=2, cls=cls)
        t(x + 20, 9, "xs", label)
    c.path("M460 5 L490 5", "redl")
    t(496, 9, "xs", "back to implement (new cycle)")
    c.path("M660 5 L690 5", "ln dash")
    t(696, 9, "xs", "control / data flow")
    c.rect(800, 0, 14, 10, rx=2, cls="des")
    t(820, 9, "xs", "designed, not built yet")
    c.raw("</g>")

    cards = (
        (
            20,
            "Why it is hard to break",
            (
                "Only one module writes state; illegal moves are refused",
                "Checks always come from the base branch",
                "Read-only agents physically cannot change files",
                "Every step resumable after a crash; nothing busy-loops",
            ),
        ),
        (
            605,
            "Ownership",
            (
                "Proprietary, © Mahmoud Said Hassan",
                "Clean-room from the owner's own spec + charter",
                "Independent similarity audit before v1.0 (docs/PROVENANCE.md)",
                "One tool, any project: uv tool install → forge init",
            ),
        ),
    )
    for x, title, items in cards:
        c.rect(x, 790, 575, 104, rx=10, cls="box")
        t(x + 12, 810, "t", title)
        for i, item in enumerate(items):
            t(x + 16, 830 + 17 * i, "s", f"•  {item}", extra=' style="font-size:11.5px"')

    c.status_legend(20, 910, step=165)
    t(
        20,
        940,
        "xs",
        "Status badges and dots are computed by scripts/render_factory_diagram.py from "
        "docs/assets/factory-status.toml and the files present on the branch.",
    )

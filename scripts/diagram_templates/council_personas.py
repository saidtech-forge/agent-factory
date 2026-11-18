# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""The Council by persona: how the roster is chosen, the seats, the tally and where the Council sits, with status."""

from __future__ import annotations

from .svgkit import Canvas, wrap

NAME = "council-personas"
TITLE = "Agent Factory Council: seats are roles, picked by the ticket's topic"
SLOTS = (
    "council",
    "steps",
    "jev",
    "roster",
    "library",
    "seats",
    "tally",
    "outcomes",
    "budget",
    "verify",
    "signoff",
    "land",
    "landed",
)

TOP = 56
TOPICS = (
    ("Topic of the ticket", "Required seats", "Optional seats"),
    (
        "API or database schema (api-schema + sensitive)",
        "Architect · Database engineer · QA · Security (if high risk, data or security)",
        "Product owner",
    ),
    ("Screen or user journey (ui-journey)", "UX designer · Product owner · QA", "Architect"),
    (
        "Pricing, billing, business rules (pricing-billing)",
        "Business analyst · Project manager · Security · Cost",
        "Product owner",
    ),
    ("Infrastructure, CI, deployment (infra)", "DevOps · Security · Architect", "Cost"),
    ("Anything else (general, default)", "Architect · QA", "Product owner · Project manager · Business analyst"),
)
ROLES = (
    ("Role", "Responsible for", "Can block when"),
    (
        "Product owner / analyst (PA) product-owner",
        "The problem, user value, acceptance criteria, scope and priority, roadmap trade-offs",
        "Acceptance criteria not met, or the work drifts from what was asked (acceptance, scope)",
    ),
    (
        "Business analyst (BA) business-analyst",
        "Business process, business rules, data definitions, stakeholders",
        "A business rule or data definition is wrong (rules)",
    ),
    (
        "Project manager (PM) project-manager",
        "Delivery, sequencing, dependencies, timeline risk",
        "A dependency isn't ready, or it puts delivery at risk (delivery)",
    ),
)


def render(ctx) -> str:
    c = Canvas(
        1200,
        0,
        title=TITLE,
        s=10,
        xs=9,
        desc="Roster rules pick role-based council seats from the ticket's facts; read-only seats vote in "
        "parallel; plain code tallies the votes with scoped vetoes.",
    )
    council = ctx.status("council")
    c.text(20, 26, "h2", TITLE)
    c.badge(1180, 13, 16, council)
    c.text(
        20,
        45,
        "sub",
        "Same LLM provider allowed · each seat has its own mandate and veto scope · plain code picks "
        "the roster and counts the votes · example ticket: API + database schema change, high risk",
    )
    c.raw(f'<g transform="translate(0,{TOP})">')
    _roster(c, ctx)
    _library(c, ctx)
    _seats(c, ctx)
    _tally(c, ctx)
    _strip(c, ctx)
    y = _table(c, 770, TOPICS, (360, 470, 330))
    y = _table(c, y + 12, ROLES, (300, 460, 400))
    c.status_legend(20, y + 16, step=165)
    c.text(
        20,
        y + 42,
        "xs",
        "Status badges and dots are computed by scripts/render_factory_diagram.py from "
        "docs/assets/factory-status.toml and the files present on the branch.",
    )
    c.raw("</g>")
    c.height = TOP + y + 56
    return c.finish()


def _roster(c: Canvas, ctx) -> None:
    t = c.text
    t(20, 22, "hd", "1 · CHOOSE THE ROSTER (DETERMINISTIC FIRST)")
    boxes = (
        (
            20,
            170,
            "src",
            None,
            "Ticket",
            ('"Add tenant_id to runs', 'API and migrate data"'),
            "request text = untrusted data",
        ),
        (
            216,
            200,
            "agent",
            "steps",
            "Triage facts",
            ("type: feature · risk: high", "surfaces: data", "paths: services/api/**, alembic/**", "labels: migration"),
            "",
        ),
        (
            442,
            190,
            "det",
            "jev",
            "JEV route",
            (
                "template: critical",
                "model tier: heavy thinker",
                "council-needed: yes (rule, no LLM)",
                "budget: $3 / ticket",
            ),
            "",
        ),
        (
            658,
            250,
            "det",
            "roster",
            "Roster rules (.forge/config.toml)",
            (
                "api-schema: data or api/migration paths",
                "  → architect, db, qa · sensitive: high or",
                "  data/security → + security · min 3, max 7",
                "optional: product-owner · + surface floor",
            ),
            "",
        ),
        (
            934,
            246,
            "agent",
            "roster",
            "Optional agent pick",
            (
                "fills open places only from the",
                "computed optional candidates",
                "cannot drop a required seat",
                "→ final roster: 4 voting + 1 advisory",
            ),
            "",
        ),
    )
    for x, w, cls, slot, title, lines, note in boxes:
        if slot:
            st = ctx.status(slot)
            c.box(x, 32, w, 92, cls, st, rx=8)
            c.dot(x + w - 10, 42, st)
        else:
            c.rect(x, 32, w, 92, rx=8, cls=cls)
        t(x + 12, 52, "t", title)
        step = 13 if slot is None else 14
        for i, line in enumerate(lines):
            t(x + 12, 68 + step * i, "s", line)
        if note:
            t(x + 12, 100, "xs", note)
    for x in (190, 416, 632, 908):
        c.path(f"M{x} 78 L{x + 24} 78", arrow="a")


def _library(c: Canvas, ctx) -> None:
    t = c.text
    lib = ctx.status("library")
    t(20, 160, "hd", "ROLE LIBRARY")
    c.badge(220, 149, 14, lib, size=8.5)
    c.box(20, 170, 200, 404, "box", lib)
    t(32, 190, "s", "built in · projects add or override in")
    t(32, 203, "s", ".forge/council/personas/*.md")
    personas = (
        ("Solution architect", True),
        ("Product owner / analyst (PA)", False),
        ("Business analyst (BA)", False),
        ("Project manager (PM)", False),
        ("Security engineer", True),
        ("QA lead", True),
        ("Database engineer", True),
        ("DevOps / SRE", False),
        ("UX designer", False),
        ("Cost / FinOps", False),
    )
    for i, (name, picked) in enumerate(personas):
        y = 214 + 30 * i
        c.rect(32, y, 176, 24, rx=12, cls="on" if picked else "chip")
        t(44, y + 16, "s", name)
    t(32, 528, "xs", "Each role file: mandate · what it must check ·")
    t(32, 541, "xs", "evidence it needs · veto scope")
    t(32, 560, "xs", "purple = picked for this ticket")
    c.path("M220 300 L246 300", arrow="a")


def _seats(c: Canvas, ctx) -> None:
    t = c.text
    seats = ctx.status("seats")
    t(250, 160, "hd", "2 · COUNCIL SEATS: READ-ONLY, RUN IN PARALLEL")
    c.badge(890, 149, 14, seats, size=8.5)
    c.rect(250, 170, 640, 404, rx=10, cls="box")
    cards = (
        (
            264,
            184,
            "Solution architect",
            "mandate: boundaries, contracts, coupling",
            "veto scope: architecture (contract, layering)",
            "member: h-architect · Hermes profile solution-architect",
            "VERDICT: APPROVE persona=solution-architect",
        ),
        (
            576,
            184,
            "Database engineer · decisive (data)",
            "mandate: schema, migration, data safety",
            "veto scope: data (irreversible, locking, data loss)",
            "member: h-db · Hermes profile db-engineer",
            "VERDICT: APPROVE persona=db-engineer",
        ),
        (
            264,
            300,
            "Security engineer",
            "mandate: authz, tenant isolation, secrets",
            "veto scope: security",
            "member: h-security · Hermes profile security-engineer",
            "VERDICT: CHANGES persona=security-engineer scope=security",
        ),
        (
            576,
            300,
            "QA lead",
            "mandate: tests prove every acceptance criterion",
            "veto scope: tests (missing or weakened)",
            "member: h-qa · Hermes profile qa-tester",
            "VERDICT: APPROVE persona=qa-lead",
        ),
    )
    for x, y, title, mandate, veto, member, verdict in cards:
        c.box(x, y, 300, 104, "agent", seats, rx=8)
        t(x + 12, y + 20, "t", title)
        t(x + 12, y + 36, "s", mandate)
        t(x + 12, y + 50, "s", veto)
        t(x + 12, y + 68, "xs", member)
        c.rect(x + 12, y + 76, 276, 20, rx=4, cls="chip")
        size = ' style="font-size:8.6px"' if "scope=" in verdict else ""
        t(x + 20, y + 90, "xs", verdict, extra=size)
    c.rect(264, 416, 612, 62, rx=8, cls="adv")
    t(276, 436, "t", "Advisory seat: Product owner / analyst (optional persona not seated)")
    t(276, 452, "s", "member: c-oc (OpenCode free model) · verdict recorded and shown, never counted, never a veto")
    t(276, 467, "xs", "VERDICT: APPROVE persona=product-owner (advisory)")
    for y, cls, line in (
        (496, "t", "Same provider is fine"),
        (
            511,
            "s",
            "All 4 voting seats share one provider (openai-codex via Hermes profiles): different roles, "
            "prompts, evidence.",
        ),
        (531, "t", "One independence guard (on high risk, can be switched off)"),
        (546, "s", "The decisive seat for the changed surface (here: database engineer) must not be the exact"),
        (559, "s", "runtime + model + profile that implemented: a model repeats its own blind spots."),
        (570, "xs", "Not waivable: SPEC §5 still needs one APPROVE from a seat on a different runtime or model."),
    ):
        t(264, y, cls, line)
    c.path("M890 300 L914 300", arrow="a")


def _tally(c: Canvas, ctx) -> None:
    t = c.text
    tally = ctx.status("tally")
    t(918, 160, "hd", "3 · TALLY: PLAIN CODE")
    c.badge(1180, 149, 14, tally, size=8.5)
    c.box(918, 170, 262, 230, "det", tally)
    for y, cls, line in (
        (192, "t", "Rules, in order"),
        (212, "s", "1  quorum: all required seats answered, ≥ 2 votes"),
        (230, "s", "2  in-scope veto: ESCALATE, then CHANGES"),
        (248, "s", "3  out-of-scope objection → dissent, no veto"),
        (266, "s", "4  ≥ 2/3 of valid votes APPROVE → pass"),
        (284, "s", "5  tie or no quorum → needs-owner"),
        (302, "s", "6  advisory seats never counted"),
        (326, "t", "This ticket"),
        (344, "s", "3 APPROVE · 1 CHANGES (security,"),
        (358, "s", "in scope) → veto wins → CHANGES"),
        (378, "xs", "all verdicts, vetoes and dissent saved"),
        (390, "xs", "to council-N-<role>.md + audit events"),
    ):
        t(932, y, cls, line)
    outcomes = ctx.status("outcomes")
    for x, w, cls, title, sub in (
        (918, 80, "term", "APPROVE", "→ landing gate"),
        (1006, 80, "agent", "CHANGES", "→ implement"),
        (1094, 86, "wait", "ESCALATE", "→ needs-owner"),
    ):
        c.rect(x, 414, w, 44, rx=8, cls=cls)
        t(x + 8, 432, "t", title)
        t(x + 8, 447, "xs", sub)
    c.dot(1173, 421, outcomes)
    c.path("M1049 400 L1049 412", arrow="a")
    budget = ctx.status("budget")
    c.dot(922, 477, budget)
    for y, line in (
        (480, "Budget: roster cost estimated before seats run; over"),
        (492, "$1.50 or the ticket/run/day budget → drop advisory,"),
        (504, "label, optional seats; never below quorum."),
    ):
        t(932, y, "xs", line)
    t(932, 522, "xs", "Seats are read-only: native tool limits + a")
    t(932, 534, "xs", "before/after file check.")


def _strip(c: Canvas, ctx) -> None:
    t = c.text
    t(20, 606, "hd", "WHERE THE COUNCIL SITS IN THE TICKET LIFECYCLE")
    steps = (
        (20, 96, "agent", "steps", "triage"),
        (130, 96, "agent", "steps", "plan"),
        (240, 110, "agent", "steps", "implement"),
        (364, 96, "det", "verify", "verify"),
        (474, 110, "agent", "steps", "review panel"),
        (892, 96, "det", "land", "land"),
        (1002, 96, "term", "landed", "landed"),
    )
    for x, w, cls, slot, label in steps:
        st = ctx.status(slot)
        c.box(x, 616, w, 40, cls, st, rx=7)
        t(x + 12, 641, "t", label)
        c.dot(x + w - 9, 625, st)
    sign = ctx.status("signoff")
    c.box(598, 616, 280, 40, "agent", sign, rx=7, extra=' style="stroke-width:2.4"')
    t(610, 633, "t", "sign-off")
    t(610, 648, "xs", "one signer, or the Council when a JEV rule says so (no LLM)")
    c.dot(869, 625, sign)
    for x in (116, 226, 350, 460, 584, 878, 988):
        c.path(f"M{x} 636 L{x + 12} 636", arrow="a")
    c.path("M738 656 L738 680 L296 680 L296 658", "redl", arrow="r")
    t(420, 694, "xs", "Council CHANGES → back to implement (counts as a cycle, max 3)", extra=' style="fill:#f43f5e"')
    t(
        20,
        720,
        "s",
        "Council-needed rules: high risk, security surface, protected, migration or money paths, signer "
        "ESCALATE (appeal), split review at the cycle limit.",
    )
    t(
        20,
        738,
        "s",
        "Roster rules and personas are snapshotted with the route and the roster is saved: later config "
        "edits never change a ticket in flight; saved required seats stay required.",
    )
    c.raw('<g transform="translate(20,750)">')
    for x, cls, label in (
        (0, "agent", "AI agent step"),
        (110, "det", "plain code"),
        (210, "adv", "advisory, not counted"),
        (350, "wait", "goes to you"),
        (450, "term", "done"),
        (530, "des", "designed, not built yet"),
    ):
        c.rect(x, 0, 14, 10, rx=2, cls=cls)
        t(x + 20, 9, "xs", label)
    c.raw("</g>")


def _table(c: Canvas, top: float, rows: tuple[tuple[str, str, str], ...], widths: tuple[int, int, int]) -> float:
    size = 11.0
    y = top
    for index, row in enumerate(rows):
        cells = [wrap(text, w - 16, size) for text, w in zip(row, widths, strict=True)]
        height = 10 + 14 * max(len(lines) for lines in cells)
        x = 20
        for col, (lines, w) in enumerate(zip(cells, widths, strict=True)):
            c.rect(x, y, w, height, rx=0, cls="th" if index == 0 else "chip")
            bold = index == 0 or col == 0
            for i, line in enumerate(lines):
                c.text(
                    x + 8,
                    y + 17 + 14 * i,
                    "t" if bold else "s",
                    line,
                    extra=f' style="font-size:{11.5 if bold else 11}px"',
                )
            x += w
        y += height
    return y

# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""P4.1-P4.4 and the P4.7 trimming rule as pure functions: the persona library (built-in and base-branch project
personas), roster rules by topic with the 7.3.2 worked examples, seat assignment with the independence guard, the
cost trim of the 7.6 examples, and the scoped-veto tally with an exhaustive table."""

from __future__ import annotations

import dataclasses
import itertools
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agent_factory.config import ConfigError, parse_config
from agent_factory.ext import council
from agent_factory.ext.council import (
    ABSENT,
    APPROVE,
    CHANGES,
    ESCALATE,
    NOQUORUM,
    NOTINDEPENDENT,
    TIE,
    Ballot,
    Ident,
    RosterFacts,
    Rule,
)
from agent_factory.ext.settings import Member

NOW = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)
LIBRARY = council.build_library(council.builtin_personas(), [])


def snap_for(tmp_path: Path, extra: str = "") -> dict:
    cfg = parse_config(tmp_path, "[council]\n" + extra)
    return council.snapshot_settings(cfg, LIBRARY)


def facts(risk="medium", surfaces=(), labels=(), paths=(), type="feature", route=None) -> RosterFacts:
    return RosterFacts(risk, tuple(surfaces), type, tuple(labels), tuple(paths), route)


def persona_text(name: str, **overrides) -> str:
    fields = {
        "name": f'"{name}"',
        "title": '"Legal reviewer"',
        "aliases": "[]",
        "mandate": '"Licences and regulatory duties."',
        "checks": '["licences are compatible"]',
        "evidence": '["diff"]',
        "veto_scope": '["legal"]',
        "decisive_for": "[]",
    }
    fields.update(overrides)
    front = "\n".join(f"{key} = {value}" for key, value in fields.items() if value is not None)
    return f"+++\n{front}\n+++\nYou are the legal reviewer on an Agent Factory council.\n"


# ---------------------------------------------------------------- P4.1: persona library


def test_builtin_personas_load_with_their_mandate_checks_evidence_and_scope():
    assert sorted(LIBRARY.personas) == sorted(
        [
            "solution-architect",
            "product-owner",
            "business-analyst",
            "project-manager",
            "security-engineer",
            "qa-lead",
            "db-engineer",
            "devops-sre",
            "ux-designer",
            "cost-finops",
        ]
    )
    for persona in LIBRARY.personas.values():
        assert persona.mandate and persona.checks and persona.evidence and persona.veto_scope and persona.body
        assert persona.source == "builtin" and len(persona.sha256) == 64
        assert Path(persona.path).read_text(encoding="utf-8").startswith("<!-- Copyright (c) 2026 Mahmoud Said")
    security = LIBRARY.personas["security-engineer"]
    assert security.veto_scope == ("security",) and security.decisive_for == ("security",)
    assert security.skills == ("security-review",)
    assert {name: p.decisive_for for name, p in LIBRARY.personas.items() if p.decisive_for} == {
        "security-engineer": ("security",),
        "db-engineer": ("data",),
        "devops-sre": ("infra",),
        "ux-designer": ("ui",),
    }


def test_aliases_resolve_to_the_canonical_persona_everywhere(tmp_path):
    assert LIBRARY.resolve("pa") == LIBRARY.resolve("product-analyst") == "product-owner"
    cfg = parse_config(
        tmp_path,
        '[groups.g]\nmembers = [{ name = "m", runtime = "claude" }]\n[council]\ndefault_roster = "r"\n'
        '[council.assign]\npa = ["m"]\n'
        "[council.rosters.r]\norder = 1\nrequired = ['product-analyst', 'qa-lead']\nlead = 'pa'\n",
    )
    assert cfg.council.assign == {"product-owner": ("m",)}
    assert cfg.council.rosters["r"].required == ("product-owner", "qa-lead")
    assert cfg.council.rosters["r"].lead == "product-owner"


def test_the_three_product_personas_have_disjoint_veto_scopes():
    scopes = [
        set(LIBRARY.personas[name].veto_scope) for name in ("product-owner", "business-analyst", "project-manager")
    ]
    assert all(not (a & b) for a, b in itertools.combinations(scopes, 2))
    assert LIBRARY.personas["product-owner"].veto_scope == ("acceptance", "scope")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("no front matter\n", "starts with a +++ TOML front matter block"),
        ("+++\nname = \n+++\nbody\n", "malformed front matter"),
        (persona_text("legal", decisive_for='["legal"]'), "decisive_for must list SPEC surfaces"),
        (persona_text("legal", mandate=None), "mandate must be a non-empty string"),
        (persona_text("legal", veto_scope="[]"), "veto_scope must not be empty"),
        (persona_text("legal", chair="true"), "unknown front matter key(s): chair"),
        (persona_text("other"), "must equal the file name"),
        ("+++\nname = 'legal'\n", "not closed"),
        (persona_text("r2-legal"), "reserved for seat ids"),
    ],
)
def test_a_malformed_persona_raises_a_config_error_naming_the_file(text, message):
    with pytest.raises(ConfigError) as caught:
        stem = "r2-legal" if "r2-legal" in text else "legal"
        council.parse_persona(text, f".forge/council/personas/{stem}.md", stem, "project")
    assert message in str(caught.value) and "legal.md" in str(caught.value)


def test_a_body_over_16_kib_is_refused():
    text = persona_text("legal").replace("You are", "x" * (16 * 1024) + " You are")
    with pytest.raises(ConfigError, match="larger than 16 KiB"):
        council.parse_persona(text, "legal.md", "legal", "project")


def test_a_duplicate_alias_raises_naming_the_file():
    one = council.parse_persona(persona_text("legal", aliases='["law"]'), "a/legal.md", "legal", "project")
    two = council.parse_persona(persona_text("compliance", aliases='["law"]'), "a/compliance.md", "compliance", "p")
    with pytest.raises(ConfigError, match="compliance.md.*alias 'law'"):
        council.build_library(council.builtin_personas(), [one, two])
    clash = council.parse_persona(persona_text("legal", aliases='["pa"]'), "a/legal.md", "legal", "project")
    with pytest.raises(ConfigError, match="alias 'pa'"):
        council.build_library(council.builtin_personas(), [clash])


def test_project_personas_come_from_the_base_branch_only(make_forge_repo):
    repo = make_forge_repo("[council]\n")
    override = persona_text("qa-lead", title='"QA lead (project)"', veto_scope='["tests"]')
    repo.write(".forge/council/personas/qa-lead.md", override)
    repo.write(".forge/council/personas/legal.md", persona_text("legal"))
    repo.commit("chore: project personas")
    repo.push()
    # an uncommitted edit and a persona that only exists on a ticket branch are never read
    repo.write(".forge/council/personas/legal.md", persona_text("legal", title='"Edited locally"'))
    repo.git("checkout", "-q", "-b", "forge/T1")
    repo.write(".forge/council/personas/sneaky.md", persona_text("sneaky"))
    repo.commit("feat: a persona that reviews itself")
    cfg = parse_config(repo.root, "[council]\n")
    library = council.load_library(cfg)
    assert library.base == repo.git("rev-parse", "origin/main")
    assert library.personas["qa-lead"].source == "project" and library.personas["qa-lead"].title == "QA lead (project)"
    assert library.personas["legal"].title == "Legal reviewer" and "sneaky" not in library.personas
    assert "legal" in library.scopes and library.personas["security-engineer"].source == "builtin"
    snap = council.snapshot_settings(cfg, library)
    assert snap["personas"]["qa-lead"]["sha256"] == library.personas["qa-lead"].sha256
    assert council.snapshot_library(cfg, snap).personas["legal"].body.startswith("You are the legal reviewer")


def test_the_snapshot_keeps_reading_its_own_personas_dir(make_forge_repo):
    repo = make_forge_repo("[council]\n")
    repo.write(".forge/council/personas/legal.md", persona_text("legal"))
    repo.commit("chore: a project persona")
    repo.push()
    snap = council.snapshot_settings(parse_config(repo.root, "[council]\n"))
    moved = parse_config(repo.root, "[council]\npersonas_dir = 'elsewhere'\n")  # edited after routing
    assert council.snapshot_library(moved, snap).personas["legal"].source == "project"


def test_a_snapshot_refuses_a_persona_whose_content_changed(make_forge_repo):
    repo = make_forge_repo("[council]\n")
    cfg = parse_config(repo.root, "[council]\n")
    snap = council.snapshot_settings(cfg, council.load_library(cfg))
    snap["personas"]["qa-lead"]["sha256"] = "0" * 64
    with pytest.raises(council.CouncilError, match="qa-lead .* changed since the ticket was routed"):
        council.snapshot_library(cfg, snap)


def test_the_route_snapshot_freezes_rosters_and_personas_until_reroute(make_forge_repo):
    from agent_factory.ext import jev
    from agent_factory.state import Store

    jev_text = "[jev]\n[jev.templates.standard]\norder = 10\n"
    repo = make_forge_repo(jev_text + "[council]\n")
    cfg = parse_config(repo.root, jev_text + "[council]\n")
    store = Store(repo.root)
    ticket = store.create_ticket("adhoc", "1", "Add a field", "Add a column to runs and expose it in the API.")
    route = jev.decide_route(cfg, store, ticket, "VERDICT: ACCEPT risk=high surfaces=data\n\nok")
    frozen = route["council"]
    assert frozen["rosters_source"] == "builtin" and "sensitive" in frozen["rosters"]
    assert frozen["persona_base"] == repo.git("rev-parse", "origin/main")
    edited = parse_config(
        repo.root,
        jev_text + "[council]\ndefault_roster = 'tiny'\n"
        "[council.rosters.tiny]\norder = 1\nrequired = ['qa-lead', 'ux-designer']\nlead = 'qa-lead'\n",
    )
    ticket = store.get(ticket.id)
    assert ticket.route["council"] == frozen  # a config edit never reaches the in-flight ticket
    pick = council.select_roster(ticket.route["council"], LIBRARY, facts("high", ["data"]))
    assert "security-engineer" in pick.required
    rerouted = jev.reroute(edited, store, ticket, "standard", force=True)
    assert set(rerouted["council"]["rosters"]) == {"tiny"}
    store.close()


def test_a_config_naming_a_persona_missing_on_the_base_branch_is_recorded_as_an_error(tmp_path):
    folder = tmp_path / ".forge" / "council" / "personas"
    folder.mkdir(parents=True)
    (folder / "legal.md").write_text(persona_text("legal"), encoding="utf-8")  # in the working tree only
    cfg = parse_config(tmp_path, "[council]\nbaseline = ['legal']\n")
    snap = council.snapshot_or_error(cfg)
    assert "missing from the library at the base branch: legal" in snap["error"]


# ---------------------------------------------------------------- P4.2: roster rules


WORKED = [
    # (facts, base rosters, deciding personas, label seats, decisive)
    (
        facts("high", ["data"], paths=["services/api/runs.py", "alembic/versions/0042_runs.py"]),
        ["sensitive", "api-schema"],
        ["security-engineer", "solution-architect", "db-engineer", "qa-lead"],
        [],
        ["db-engineer"],
    ),
    (
        facts("medium", paths=["src/app/api/orders.py"]),
        ["api-schema"],
        ["solution-architect", "db-engineer", "qa-lead"],
        [],
        ["solution-architect"],
    ),
    (facts("low", ["ui"]), ["ui-journey"], ["ux-designer", "product-owner", "qa-lead"], [], ["ux-designer"]),
    (
        facts("medium", ["security"], labels=["billing"]),
        ["sensitive"],
        ["security-engineer", "solution-architect", "qa-lead"],
        ["business-analyst", "project-manager", "cost-finops"],
        ["security-engineer"],
    ),
    (
        facts("medium", labels=["billing"]),
        ["general"],
        ["solution-architect", "qa-lead", "product-owner"],
        ["business-analyst", "project-manager", "security-engineer", "cost-finops"],
        ["solution-architect"],
    ),
    (
        facts("medium", paths=["src/app/billing/invoice.py"]),
        ["pricing-billing"],
        ["business-analyst", "project-manager", "security-engineer", "cost-finops"],
        [],
        ["business-analyst"],
    ),
    (
        facts("high", ["infra", "security"], paths=[".github/workflows/ci.yml"]),
        ["sensitive", "infra"],
        ["security-engineer", "devops-sre", "solution-architect"],
        [],
        ["security-engineer", "devops-sre"],
    ),
    (
        facts("medium", ["data", "ui"], paths=["services/api/handler.py", "web/page.tsx"]),
        ["sensitive", "api-schema", "ui-journey"],
        ["security-engineer", "solution-architect", "db-engineer", "qa-lead", "ux-designer", "product-owner"],
        [],
        ["db-engineer", "ux-designer"],
    ),
    (
        facts("medium", ["security"]),
        ["sensitive"],
        ["security-engineer", "solution-architect", "qa-lead"],
        [],
        ["security-engineer"],
    ),
    (
        facts("low", type="docs", paths=["docs/guide.md"]),
        ["general"],
        ["solution-architect", "qa-lead", "product-owner"],
        [],
        ["solution-architect"],
    ),
]


@pytest.mark.parametrize(("ticket", "rosters", "deciding", "labels", "decisive"), WORKED)
def test_every_worked_example_of_7_3_2(tmp_path, ticket, rosters, deciding, labels, decisive):
    pick = council.select_roster(snap_for(tmp_path), LIBRARY, ticket)
    assert pick.error is None
    assert list(pick.rosters) == rosters
    assert sorted([*pick.required, *pick.picked]) == sorted(deciding)
    assert list(pick.label_seats) == labels and sorted(pick.decisive) == sorted(decisive)
    assert len(pick.deciding) <= 7 and len(pick.deciding) >= 3


def test_the_default_roster_is_marked_and_the_fired_keys_are_recorded(tmp_path):
    snap = snap_for(tmp_path)
    pick = council.select_roster(snap, LIBRARY, WORKED[0][0])
    assert pick.source == "rules" and pick.fired == {
        "sensitive": ("surfaces", "risks"),
        "api-schema": ("surfaces", "paths"),
    }
    assert council.select_roster(snap, LIBRARY, facts()).source == "default"


def test_labels_count_only_for_rosters_that_trust_them(tmp_path):
    snap = snap_for(tmp_path)
    snap["rosters"]["pricing-billing"]["trust_labels"] = False
    pick = council.select_roster(snap, LIBRARY, facts(labels=["billing"]))
    assert pick.label_seats == () and pick.label_rosters == ()


def test_a_label_seat_never_pushes_past_max_seats_or_to_the_owner(tmp_path):
    snap = snap_for(tmp_path, "max_seats = 5\n")
    pick = council.select_roster(snap, LIBRARY, facts(labels=["billing"]))
    assert pick.error is None and len(pick.deciding) == 5
    assert pick.label_seats == ("business-analyst", "project-manager")
    assert pick.skipped == (("security-engineer", "max_seats"), ("cost-finops", "max_seats"))


def test_a_router_pick_is_used_only_when_it_names_exactly_the_open_places_from_the_candidates(tmp_path):
    snap = snap_for(tmp_path)
    ticket = facts()
    rules = council.select_roster(snap, LIBRARY, ticket)
    assert rules.picked == ("product-owner",) and rules.candidates[:3] == (
        "product-owner",
        "project-manager",
        "business-analyst",
    )
    assert council.select_roster(snap, LIBRARY, ticket, picks=["business-analyst"]).picked == ("business-analyst",)
    for bad in (["ux-designer"], ["business-analyst", "project-manager"], [], ["qa-lead"]):
        assert council.select_roster(snap, LIBRARY, ticket, picks=bad).picked == rules.picked


def test_required_seats_over_max_seats_go_to_the_owner(tmp_path):
    snap = snap_for(tmp_path, "max_seats = 4\n")
    pick = council.select_roster(snap, LIBRARY, WORKED[7][0])
    assert pick.error == "council roster needs 6 seats, max_seats = 4"


def test_a_sensitive_only_security_ticket_fills_to_min_seats_from_the_default_roster(tmp_path):
    pick = council.select_roster(snap_for(tmp_path), LIBRARY, facts("medium", ["security"]))
    assert pick.required == ("security-engineer",) and pick.picked == ("solution-architect", "qa-lead")
    assert len(pick.deciding) >= 2  # reaches quorum


def test_a_library_smaller_than_min_seats_is_not_convened(tmp_path):
    snap = snap_for(
        tmp_path,
        "min_seats = 3\ndefault_roster = 'tiny'\n"
        "[council.rosters.tiny]\norder = 1\nrequired = ['qa-lead']\nlead = 'qa-lead'\n",
    )
    pick = council.select_roster(snap, LIBRARY, facts())
    assert pick.error is not None and pick.error.startswith("council roster below min_seats")


def test_a_baseline_persona_survives_a_topic_that_replaces_the_default(tmp_path):
    infra = facts("medium", ["infra"], paths=["deploy/app.yaml"])
    assert "qa-lead" not in council.select_roster(snap_for(tmp_path), LIBRARY, infra).deciding
    pick = council.select_roster(snap_for(tmp_path, 'baseline = ["qa-lead"]\n'), LIBRARY, infra)
    assert "qa-lead" in pick.required


def test_a_later_council_keeps_saved_required_seats_and_saved_label_seats_stay_label_seats(tmp_path):
    snap = snap_for(tmp_path)
    first = council.select_roster(snap, LIBRARY, facts(labels=["billing"]))
    later = council.select_roster(snap, LIBRARY, facts("medium", ["ui"]), saved=first.saved())
    assert set(first.required) <= set(later.required)  # saved required stays required
    # saved label seats rejoin as label seats: kept while max_seats allows, dropped (never required) beyond it
    assert not set(first.label_seats) & set(later.required)
    assert set(first.label_seats) <= set(later.label_seats) | {persona for persona, _ in later.skipped}
    assert later.skipped == (("cost-finops", "max_seats"),) and len(later.deciding) == 7
    assert first.picked[0] in later.picked or first.picked[0] in later.required


def test_a_later_council_keeps_saved_optional_seats_when_required_seats_grow(tmp_path):
    snap = snap_for(tmp_path)
    first = council.select_roster(snap, LIBRARY, facts())
    assert first.picked == ("product-owner",)
    later = council.select_roster(
        snap, LIBRARY, facts("medium", ["infra"], paths=["deploy/app.yaml"]), saved=first.saved()
    )
    assert set(later.required) == {"devops-sre", "security-engineer", "solution-architect", "qa-lead"}
    assert later.picked == ("product-owner",) and later.kept == ("product-owner",) and later.error is None
    assert later.open_places == 0 and "product-owner" not in later.fill_candidates


def test_a_merged_roster_over_max_seats_goes_to_the_owner(tmp_path):
    snap = snap_for(tmp_path, "min_seats = 3\nmax_seats = 3\n")
    first = council.select_roster(snap, LIBRARY, facts())
    assert first.error is None and set(first.deciding) == {"solution-architect", "qa-lead", "product-owner"}
    later = council.select_roster(snap, LIBRARY, facts("medium", ["infra"]), saved=first.saved())
    assert later.error is not None and later.error.startswith("council roster needs")


ALL_FACTS = [
    facts(risk, surfaces, labels, paths)
    for risk in ("low", "medium", "high")
    for surfaces in ((), ("ui",), ("security",), ("data",), ("infra",), ("data", "ui"), ("infra", "security"))
    for labels in ((), ("billing",))
    for paths in ((), ("src/app/api/x.py",), ("deploy/x.yaml",), ("src/a/billing/b.py",))
]


def test_property_the_roster_holds_the_surface_floor_and_the_baseline(tmp_path):
    snap = snap_for(tmp_path, 'baseline = ["qa-lead"]\n')
    for ticket in ALL_FACTS:
        pick = council.select_roster(snap, LIBRARY, ticket)
        if pick.error is None:
            assert set(LIBRARY.floor(ticket.surfaces)) | {"qa-lead"} <= set(pick.required)
            assert set(pick.decisive) <= set(pick.required)


def test_property_more_facts_never_drop_a_required_seat_of_a_roster_that_still_matches(tmp_path):
    snap = snap_for(tmp_path)
    rosters = {r.name: r for r in council.rosters_of(snap)}
    for small, big in itertools.product(ALL_FACTS, ALL_FACTS):
        grows = (
            vars(small)["risk"] == vars(big)["risk"]
            and set(small.surfaces) <= set(big.surfaces)
            and set(small.paths) <= set(big.paths)
            and small.labels == big.labels
        )
        if not grows:
            continue
        before, after = (council.select_roster(snap, LIBRARY, t) for t in (small, big))
        for name in set(before.fired) & set(after.fired):
            assert set(rosters[name].required) <= set(after.required)


def test_property_adding_a_label_never_removes_any_seat(tmp_path):
    snap = snap_for(tmp_path)
    for ticket in ALL_FACTS:
        if ticket.labels:
            continue
        before = council.select_roster(snap, LIBRARY, ticket)
        after = council.select_roster(snap, LIBRARY, dataclasses.replace(ticket, labels=("billing",)))
        assert before.error == after.error
        assert set(before.deciding) <= set(after.deciding)
        assert (before.required, before.picked, before.decisive) == (after.required, after.picked, after.decisive)


# ---------------------------------------------------------------- P4.3: seats


def member(name, runtime="claude", model=None, profile=None, provider="anthropic", tier="heavy", cost_rank=None):
    return Member(name, runtime, "council", model, profile, provider, cost_rank, tier)


def ident(m: Member) -> Ident:
    return Ident(m.runtime, m.model or "", m.profile or "", m.provider)


def seat(pick, cfg_text="", group=(), health=None, implementer=None, high_risk=False, weight="heavy", tmp=None, **kw):
    settings = parse_config(tmp, "[council]\n" + cfg_text).council
    settings = dataclasses.replace(settings, **{k: v for k, v in kw.items() if k != "extra_members"})
    members = {m.name: m for m in (*group, *kw.get("extra_members", ()))}
    return council.assign_seats(
        settings,
        pick,
        members=members,
        group=list(group),
        identity=ident,
        implementer=implementer,
        high_risk=high_risk,
        weight=weight,
        health=health or {},
        now=NOW,
    )


def pick_for(tmp_path, ticket, extra=""):
    return council.select_roster(snap_for(tmp_path, extra), LIBRARY, ticket)


def test_distinct_providers_give_a_seat_no_fallback_member(tmp_path):
    group = [member(n, runtime=n, provider=n) for n in ("a", "b", "c")]
    pick = pick_for(tmp_path, WORKED[0][0])
    spread = seat(pick, "require_distinct_providers = true\n", group=group, tmp=tmp_path)
    assert all(len(s.pool) == 1 for s in spread.seats)
    assert len({s.member.provider for s in spread.seats}) == len(spread.seats) >= 2
    shared = seat(pick, group=group, tmp=tmp_path)
    assert all(len(s.pool) == 3 for s in shared.seats)  # fallbacks are free when providers may repeat


def test_one_member_on_one_provider_can_fill_every_seat(tmp_path):
    only = member("solo", model="opus")
    seating = seat(pick_for(tmp_path, WORKED[0][0]), group=[only], tmp=tmp_path)
    assert seating.error is None and len(seating.seats) == 4
    assert {s.member.name for s in seating.seats} == {"solo"}
    assert seating.seats[0].persona == "db-engineer" and seating.seats[0].decisive  # decisive seats first


def test_require_distinct_providers_applies_pairwise(tmp_path):
    group = [member("a", provider="anthropic"), member("b", runtime="codex", provider="openai")]
    group.append(member("c", runtime="opencode", provider="oc"))
    implementer = Ident("claude", "", "", "anthropic")
    extra = "require_distinct_providers = true\n"
    seating = seat(pick_for(tmp_path, facts()), extra, group=group, implementer=implementer, tmp=tmp_path)
    assert seating.error is None
    assert [s.member.name for s in seating.seats] == ["b", "c"] and seating.skipped[0][0] == "product-owner"


def test_the_guard_skips_the_implementer_on_decisive_seats_of_high_risk_tickets_only(tmp_path):
    impl = member("impl", runtime="codex", model="gpt", provider="openai")
    other = member("other", model="opus")
    implementer = ident(impl)
    pick = pick_for(tmp_path, WORKED[0][0])
    seating = seat(pick, group=[impl, other], implementer=implementer, high_risk=True, tmp=tmp_path)
    by_persona = {s.persona: s.member.name for s in seating.seats}
    assert by_persona["db-engineer"] == "other"  # decisive: guarded
    assert by_persona["qa-lead"] == "impl"  # non-decisive: not guarded
    medium = seat(pick, group=[impl, other], implementer=implementer, high_risk=False, tmp=tmp_path)
    assert {s.persona: s.member.name for s in medium.seats}["db-engineer"] == "impl"
    waived = seat(
        pick, "allow_implementer_model = true\n", [impl, other], implementer=implementer, high_risk=True, tmp=tmp_path
    )
    assert {s.persona: s.member.name for s in waived.seats}["db-engineer"] == "impl"


def test_a_decisive_seat_with_only_the_implementer_goes_to_the_owner(tmp_path):
    impl = member("impl", runtime="codex", model="gpt", provider="openai")
    seating = seat(
        pick_for(tmp_path, WORKED[0][0]), group=[impl], implementer=ident(impl), high_risk=True, tmp=tmp_path
    )
    assert seating.error.startswith("council cannot seat required persona db-engineer")


def test_an_unseatable_required_persona_waits_when_cooling_and_never_downgrades(tmp_path):
    strong, weak = member("strong", tier="heavy"), member("weak", runtime="codex", tier="standard")
    until = (NOW + timedelta(hours=1)).isoformat()
    health = {"strong": {"state": "cooling", "until": until}}
    seating = seat(pick_for(tmp_path, facts()), group=[strong, weak], health=health, tmp=tmp_path)
    assert seating.error is None and seating.wait_until == NOW + timedelta(hours=1) and seating.seats == ()
    blocked = {"strong": {"state": "blocked", "until": None}}
    seating = seat(pick_for(tmp_path, facts()), group=[strong, weak], health=blocked, tmp=tmp_path)
    assert seating.error.startswith("council cannot seat required persona")


def test_optional_seats_that_cannot_be_seated_drop_and_a_council_below_quorum_is_not_convened(tmp_path):
    a, b = member("a"), member("b")
    assign = {"solution-architect": ("a",), "qa-lead": ("a",), "product-owner": ("b",)}
    blocked = {"b": {"state": "blocked", "until": None}}
    pick = pick_for(tmp_path, facts())
    seating = seat(pick, health=blocked, tmp=tmp_path, assign=assign, extra_members=[a, b])
    assert seating.error is None and seating.skipped[0][0] == "product-owner" and len(seating.seats) == 2
    strict = seat(pick, health=blocked, tmp=tmp_path, assign=assign, extra_members=[a, b], quorum=3)
    assert strict.error == "council cannot seat a quorum"
    assert seat(pick_for(tmp_path, facts()), group=[member("free", tier="light")], tmp=tmp_path).error == (
        "council cannot seat required persona solution-architect: free: advisory only"
    )


def test_advisory_seats_take_free_members_and_unseated_optional_personas_first(tmp_path):
    strong, free = member("strong"), member("oc-free", runtime="opencode", provider="oc", tier="light", cost_rank=0)
    extra = "advisory_seats = 2\n"
    seating = seat(pick_for(tmp_path, WORKED[0][0], extra), extra, group=[strong, free], tmp=tmp_path)
    advisory = [s for s in seating.seats if s.advisory]
    assert [(s.seat, s.member.name) for s in advisory] == [
        ("advisory1-product-owner", "oc-free"),
        ("advisory2-project-manager", "oc-free"),
    ]
    assert all(s.member.name == "strong" for s in seating.deciding)


# ---------------------------------------------------------------- P4.7: trimming


def seats_for(kinds):
    out = []
    for index, kind in enumerate(kinds):
        name = f"{'advisory1-' if kind == 'advisory' else ''}p{index}"
        out.append(council.Seat(name, f"p{index}", kind, False, member(f"m{index}")))
    return out


def flat(_member):
    return 0.25


@pytest.mark.parametrize(
    ("limit", "dropped", "affordable"),
    [(1.50, (), True), (1.10, ("advisory1-p4",), True), (0.90, ("advisory1-p4",), False)],
)
def test_the_7_6_examples(limit, dropped, affordable):
    result = council.trim(seats_for(["required"] * 4 + ["advisory"]), flat, 1, limit, quorum=2)
    assert result.dropped == dropped and result.affordable is affordable


def test_optional_and_label_seats_drop_before_required_ones_and_never_below_quorum():
    seats = seats_for(["required", "optional", "optional", "label", "advisory"])
    result = council.trim(seats, flat, 1, 0.50, quorum=2)
    assert result.dropped == ("advisory1-p4", "p3", "p2") and result.affordable
    assert [s.kind for s in result.seats] == ["required", "optional"]
    tight = council.trim(seats_for(["required", "optional", "optional"]), flat, 1, 0.30, quorum=2)
    assert not tight.affordable and [s.kind for s in tight.seats] == ["required", "optional"]


def test_rounds_and_the_router_pick_count_in_the_estimate():
    assert council.estimate(seats_for(["required"] * 3), flat, 2, router=0.25) == 1.75


def test_the_member_estimate_is_the_median_of_five_priced_council_attempts():
    rows = [{"role": "council", "member": "m", "cost_usd": c, "cost_source": "reported"} for c in (1, 2, 3, 4, 9)]
    assert council.member_estimate(rows, "m", 0.25) == 3
    assert council.member_estimate(rows[:4], "m", 0.25) == 0.25
    unpriced = [{**row, "cost_source": "estimated"} for row in rows]
    assert council.member_estimate(unpriced, "m", 0.25) == 0.25


# ---------------------------------------------------------------- P4.4: tally

RULE = Rule(quorum=2, threshold=(2, 3), scoped_veto=True)


def ballot(seat, verdict, scope=(), veto_scope=("x",), required=True, advisory=False, independent=True):
    return Ballot(seat, seat, verdict, tuple(scope), tuple(veto_scope), required, advisory, independent)


def mix(*kinds, required=True):
    """Ballots from short codes: A approve, Ci/Co in- or out-of-scope changes, Ei/Eo escalate, S abstain, X absent."""
    table = {
        "A": (APPROVE, ()),
        "Ci": (CHANGES, ("x",)),
        "Co": (CHANGES, ("y",)),
        "Ei": (ESCALATE, ("x",)),
        "Eo": (ESCALATE, ("y",)),
        "S": ("ABSTAIN", ()),
        "X": (ABSENT, ()),
    }
    return [ballot(f"s{i}", *table[k], required=required) for i, k in enumerate(kinds)]


@pytest.mark.parametrize(
    ("ballots", "outcome"),
    [
        (mix("A", "A", "A"), APPROVE),
        (mix("A", "A", "Co"), APPROVE),
        (mix("A", "A", "Ci"), CHANGES),
        (mix("A", "A", "Ei"), ESCALATE),
        (mix("Ci", "Ei", "A"), ESCALATE),
        (mix("A", "Co", "Co"), CHANGES),
        ([*mix("A", "Co"), ballot("opt", ABSENT, required=False)], TIE),
        (mix("A", "A", "X"), NOQUORUM),
        (mix("A", "A", "A", "Ci"), CHANGES),
        (mix("A", "A", "A", "Eo"), APPROVE),
    ],
)
def test_every_row_of_the_7_5_table(ballots, outcome):
    assert council.tally(ballots, RULE).outcome == outcome


def test_the_diagram_tallies_and_their_verdict_lines():
    ballots = [*mix("A", "A", "A", "Ci"), ballot("advisory1-po", APPROVE, advisory=True)]
    result = council.tally(ballots, RULE)
    assert council.verdict_line(result, ["sensitive", "api-schema"]) == (
        "VERDICT: CHANGES approve=3 changes=1 escalate=0 abstain=0 absent=0 vetoes=1 outofscope=0 quorum=2 seats=4"
        " advisory=1 roster=sensitive,api-schema"
    )
    downgraded = council.tally([*mix("A", "A", "A", "Eo"), ballot("advisory1-po", APPROVE, advisory=True)], RULE)
    assert council.verdict_line(downgraded, ["sensitive", "api-schema"]).startswith(
        "VERDICT: APPROVE approve=3 changes=1 escalate=0 abstain=0 absent=0 vetoes=0 outofscope=1"
    )
    assert downgraded.dissent == ("s3",) and downgraded.veto["s3"] == "out-of-scope"


def test_the_spec_floor_needs_one_independent_approval():
    floor = dataclasses.replace(RULE, spec_floor=True)
    dependent = [dataclasses.replace(b, independent=False) for b in mix("A", "A", "A", "A")]
    assert council.tally(dependent, floor).outcome == NOTINDEPENDENT
    assert council.tally(dependent, RULE).outcome == APPROVE
    one = [*dependent[:3], dataclasses.replace(dependent[3], independent=True)]
    assert council.tally(one, floor).outcome == APPROVE


def test_the_threshold_is_an_integer_comparison():
    assert council.tally(mix("A", "A", "Co"), RULE).outcome == APPROVE  # 2/3 exactly: 2 * 3 >= 2 * 3
    assert council.tally(mix("A", "A", "Co"), dataclasses.replace(RULE, threshold=(67, 100))).outcome == TIE


def test_without_scoped_veto_every_objection_is_a_changes_vote():
    unscoped = dataclasses.replace(RULE, scoped_veto=False)
    assert council.tally(mix("A", "A", "A", "Ei"), unscoped).outcome == APPROVE
    assert council.tally(mix("A", "Ei", "Ei"), unscoped).outcome == CHANGES


def reference(kinds: tuple[str, ...], optional_last: bool) -> str:
    """An independent restatement of 7.5 for the exhaustive table."""
    required = [not (optional_last and i == len(kinds) - 1) for i in range(len(kinds))]
    if any(r and k in ("S", "X") for k, r in zip(kinds, required, strict=True)):
        return NOQUORUM
    approve = kinds.count("A")
    changes = kinds.count("Ci") + kinds.count("Co") + kinds.count("Eo")
    voters = approve + changes + kinds.count("Ei")
    if voters < 2:
        return NOQUORUM
    if "Ei" in kinds:
        return ESCALATE
    if "Ci" in kinds:
        return CHANGES
    if 3 * approve >= 2 * voters:
        return APPROVE
    if 3 * changes >= 2 * voters:
        return CHANGES
    return TIE


def test_exhaustive_table_for_1_to_7_seats_with_advisory_ballots():
    kinds = ("A", "Ci", "Co", "Ei", "Eo", "S", "X")
    advisory_sets = [(), ("A",), ("Ei", "Ci"), ("Ei", "Ei", "X")]
    checked = 0
    for size in range(1, 8):
        for combo in itertools.combinations_with_replacement(kinds, size):
            for optional_last in (False, True):
                ballots = mix(*combo)
                if optional_last:
                    ballots[-1] = dataclasses.replace(ballots[-1], required=False)
                expected = reference(combo, optional_last)
                for extra in advisory_sets:
                    advisory = [
                        dataclasses.replace(b, seat=f"advisory{i}-a", advisory=True)
                        for i, b in enumerate(mix(*extra), 1)
                    ]
                    result = council.tally([*ballots, *advisory], RULE)
                    assert result.outcome == expected, (combo, optional_last, extra)
                    assert result.counts["advisory"] == len(advisory)
                    checked += 1
    assert checked > 10_000

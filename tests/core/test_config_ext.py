# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""P0.1: config schema of the extension tables (groups, group_policy, skills, jev, council, budget, connectors)."""

from __future__ import annotations

import dataclasses
import re
import tomllib
from pathlib import Path

import pytest

from agent_factory.config import BUILTIN_ROLES, ConfigError, parse_config
from agent_factory.ext.settings import BudgetSettings, JevSettings, SkillsSettings

REPO = Path(__file__).resolve().parents[2]
DESIGN = REPO / "docs" / "design" / "council-skills-groups-jev.md"
PROPOSED_RULE_ID = "proposed.ask-or-proceed.7c1e"


def design_toml_blocks() -> list[str]:
    return re.findall(r"```toml\n(.*?)```", DESIGN.read_text(encoding="utf-8"), re.S)


def design_config() -> str:
    """Every TOML block of the design except the 6.9.6 report output (a proposal printed by `forge jev report`)."""
    return "\n".join(block for block in design_toml_blocks() if PROPOSED_RULE_ID not in block)


def fails(tmp_path: Path, text: str) -> str:
    with pytest.raises(ConfigError) as caught:
        parse_config(tmp_path, text)
    return caught.value.message


GROUPS = """\
[groups.coders]
members = [
  { name = "codex-sol", runtime = "codex", model = "gpt-6.1-sol", tier = "heavy", cost_rank = 3 },
  { name = "oc-free", runtime = "opencode", model = "free", tier = "light", cost_rank = 0 },
]
[groups.signers]
members = [{ name = "claude-sonnet", runtime = "claude", model = "sonnet", provider = "anthropic", tier = "heavy" }]
"""
COUNCIL = '[council]\ngroup = "signers"\n'


# ---------------------------------------------------------------- the design's own examples


def test_every_toml_block_of_the_design_parses_alone_and_together():
    blocks = design_toml_blocks()
    assert len(blocks) >= 10
    for block in blocks:
        tomllib.loads(block)
    tomllib.loads(design_config())  # the report output is a whole table that replaces the design's own (6.9.6)


def test_the_design_examples_validate_as_one_config(tmp_path):
    cfg = parse_config(tmp_path, design_config())
    assert set(cfg.groups) == {"coders", "reviewers", "signers", "council", "bots"}
    assert cfg.roles["implementer"]["group"] == "coders" and cfg.roles["signer"]["group"] == "signers"
    assert cfg.groups["coders"].members[0].provider == "openai"
    assert cfg.groups["coders"].sticky is True and cfg.groups["coders"].max_fallbacks == 2
    assert cfg.groups["signers"].diversity == "provider"
    assert cfg.group_policy.signatures["opencode"]["credit"] == ("Insufficient balance",)
    assert list(cfg.jev.templates) == ["lean", "standard", "critical"]
    lean = cfg.jev.templates["lean"]
    assert lean.weight == {"implementer": "light", "reviewer-*": "light"} and lean.upgrade_to == "standard"
    assert lean.budget == {"usd": 1.0, "attempts": 12} and lean.match["surfaces"] == ()
    assert cfg.jev.templates["critical"].signoff == "council"
    assert cfg.jev.decisions["failure-action"].rules[0].id == "failure.violation"
    assert cfg.jev.decisions["council-needed"].default == "council"
    assert cfg.council.approve_threshold == (2, 3) and cfg.council.advisory_seats == 1
    assert cfg.council.assign["product-owner"] == ("c-opus",)  # `pa` is the alias of product-owner
    assert cfg.council.rosters["pricing-billing"].trust_labels is True
    assert cfg.skills.source["custom-team"].trust == "instructions"
    assert cfg.skills.map["surface.security"] == ("security-review", "gha-security-review")
    mos = cfg.connectors["mahmoud-os"]
    assert mos.enabled is False and mos.workflow_template == {"release-notes": "lean", "security-change": "critical"}


def test_the_report_example_sets_trust_labels_and_validation_stays_strict(tmp_path):
    proposed = next(block for block in design_toml_blocks() if PROPOSED_RULE_ID in block)
    assert re.search(r"^trust_labels = true", proposed, re.M)  # 6.9.6 prints it for a rule on labels
    cfg = parse_config(tmp_path, proposed)  # pasteable as it is
    table = cfg.jev.decisions["ask-or-proceed"]
    assert table.trust_labels and table.rules[-1].id == PROPOSED_RULE_ID
    untrusted = re.sub(r"^trust_labels = true.*\n", "", proposed, flags=re.M)
    message = fails(tmp_path, untrusted)
    assert "trust_labels" in message and PROPOSED_RULE_ID in message


# ---------------------------------------------------------------- defaults


def test_a_config_without_the_new_tables_is_unchanged(tmp_path):
    cfg = parse_config(tmp_path, '[defaults]\nruntime = "codex"\n[roles.signer]\nruntime = "claude"\n')
    assert cfg.groups == {} and cfg.council is None and cfg.connectors == {}
    assert cfg.budget == BudgetSettings() and cfg.skills == SkillsSettings() and cfg.jev == JevSettings()
    assert cfg.roles["planner"] == {"runtime": "codex", "model": None, "profile": None, "timeout_minutes": 30}
    assert all("group" not in entry for entry in cfg.roles.values())
    old_fields = {f.name for f in dataclasses.fields(cfg)} - EXTENSION_FIELDS
    assert {name: getattr(cfg, name) for name in old_fields} == {
        "project_root": tmp_path,
        "base_branch": "main",
        "concurrency": 1,
        "max_cycles": 3,
        "verify_commands": [],
        "protected": [".forge/**", ".github/workflows/**"],
        "shell": None,
        "land_auto": False,
        "land_wait_minutes": 60,
        "required_checks": "required",
        "review_bot": None,
        "roles": cfg.roles,
        "runtimes": {},
        "sources": {},
        "review_panel": {},
        "signer_alternate": None,
        "prompt_layout": "persona-first",
        # context economy P1.1 defaults
        "weight_timeouts": {"light": 120},
        "preflight_enabled": True,
        "preflight_tools": [],
        "preflight_lock_wait_seconds": 5,
        # context economy P1.6 defaults
        "land_poll_seconds": 30,
        "land_poll_max_seconds": 300,
        "land_watch_seconds": 0,
    }


EXTENSION_FIELDS = {"groups", "group_policy", "skills", "jev", "council", "budget", "connectors"}


def test_budget_defaults_are_the_owner_decision(tmp_path):
    budget = parse_config(tmp_path, "").budget
    assert (budget.ticket_usd, budget.run_usd, budget.daily_usd) == (3.0, 25.0, 50.0)
    assert budget.ticket_attempts == 60 and budget.reserve_per_attempt_usd == 0.25
    assert budget.unknown_attempt_usd is None
    override = parse_config(tmp_path, "[budget]\nticket_usd = 2\nunknown_attempt_usd = 0.1\n").budget
    assert override.ticket_usd == 2.0 and override.run_usd == 25.0 and override.unknown_attempt_usd == 0.1


def test_jev_weight_defaults_follow_the_task_weight_rule(tmp_path):
    weight = parse_config(tmp_path, '[jev.weight]\nimplementer = "heavy"\n').jev.weight
    assert weight["implementer"] == "heavy"
    assert weight["planner"] == weight["signer"] == weight["council"] == "heavy"
    assert weight["triager"] == weight["router"] == weight["skill-ranker"] == "light"
    assert weight["reviewer-*"] == "standard"


def test_member_tier_defaults_to_standard_and_provider_to_the_runtime(tmp_path):
    member = (
        parse_config(tmp_path, '[groups.g]\nmembers = [{ name = "m", runtime = "hermes" }]\n').groups["g"].members[0]
    )
    assert (member.tier, member.provider, member.cost_rank, member.group) == ("standard", "hermes", None, "g")


def test_council_defaults(tmp_path):
    council = parse_config(tmp_path, "[council]\n").council
    assert council.appeal is True and council.mode == "replace-signer" and council.quorum == 2
    assert council.require_distinct_providers is False and council.allow_implementer_model is False
    assert council.scoped_veto is True and council.advisory_seats == 0 and council.max_usd == 1.5
    assert (council.min_seats, council.max_seats, council.rounds, council.pick) == (3, 7, 1, "rules")
    assert council.approve_threshold == (2, 3) and council.default_roster == "general"
    assert council.triggers == ("risk:high", "surface:security", "review:split-at-limit")


def test_new_roles_accept_role_tables_and_groups(tmp_path):
    cfg = parse_config(tmp_path, GROUPS + '[roles.router]\ngroup = "coders"\n[roles.council]\nmodel = "opus"\n')
    assert {"council", "router", "skill-ranker"} <= set(BUILTIN_ROLES) <= set(cfg.roles)
    assert cfg.roles["router"]["group"] == "coders" and cfg.roles["council"]["model"] == "opus"


@pytest.mark.parametrize(
    ("value", "expected"), [('"2/3"', (2, 3)), ('"1/2"', (1, 2)), ('"3/4"', (3, 4)), ('"1/1"', (1, 1))]
)
def test_fraction_thresholds_parse_exactly(tmp_path, value, expected):
    assert parse_config(tmp_path, f"[council]\napprove_threshold = {value}\n").council.approve_threshold == expected


@pytest.mark.parametrize("value", ["0.67", '"0.67"', '"3/2"', '"0/3"', '"2/0"', '"two/three"', '"2/3/4"'])
def test_non_fraction_thresholds_are_rejected(tmp_path, value):
    assert "approve_threshold" in fails(tmp_path, f"[council]\napprove_threshold = {value}\n")


# ---------------------------------------------------------------- validation errors


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        # unknown keys name the key
        ("[groups.g]\nmembers = []\ncolour = 1\n", "unknown key(s) in [groups.g]: colour"),
        (
            '[groups.g]\nmembers = [{ name = "m", runtime = "claude", rank = 1 }]\n',
            "unknown key(s) in groups.g.members[0]: rank",
        ),
        ("[group_policy]\nrate_minutes = 5\n", "unknown key(s) in [group_policy]: rate_minutes"),
        ("[skills]\nmax_skills = 2\n", "unknown key(s) in [skills]: max_skills"),
        ("[jev]\nrouter = true\n", "unknown key(s) in [jev]: router"),
        ("[jev.engine]\nbudget = 1\n", "unknown key(s) in [jev.engine]: budget"),
        ("[budget]\nmonthly_usd = 9\n", "unknown key(s) in [budget]: monthly_usd"),
        ("[council]\nchair = true\n", "unknown key(s) in [council]: chair"),
        ("[connectors.mahmoud-os]\ntoken = 'x'\n", "unknown key(s) in [connectors.mahmoud-os]: token"),
        ("[connectors.other]\nenabled = true\n", "unknown connector 'other'"),
        ("[roles.implementer]\ngroups = 'x'\n", "unknown key(s) in [roles.implementer]: groups"),
        # removed council keys of the first revision are unknown keys now
        ("[council]\nseats = 3\n", "unknown key(s) in [council]: seats"),
        ('[council]\ndiversity = "provider"\n', "unknown key(s) in [council]: diversity"),
        ("[council]\nescalate_is_veto = true\n", "unknown key(s) in [council]: escalate_is_veto"),
        # groups
        ("[groups.g]\nmembers = []\n", "groups.g.members must list at least one member"),
        (
            '[groups.g]\nmembers = [{ name = "m", runtime = "ghost" }]\n',
            "groups.g.members[0].runtime: unknown runtime 'ghost'",
        ),
        ('[groups.g]\nmembers = [{ runtime = "claude" }]\n', "groups.g.members[0].name is required"),
        (
            '[groups.g]\npolicy = "random"\nmembers = [{ name = "m", runtime = "claude" }]\n',
            "groups.g.policy must be one of",
        ),
        (
            '[groups.g]\ndiversity = "vendor"\nmembers = [{ name = "m", runtime = "claude" }]\n',
            "groups.g.diversity must be one of",
        ),
        (
            "[groups.g]\nmax_fallbacks = 6\nmembers = [{ name = 'm', runtime = 'claude' }]\n",
            "groups.g.max_fallbacks must be <= 5",
        ),
        ('[groups.g]\nmembers = [{ name = "m", runtime = "claude", tier = "huge" }]\n', "tier must be one of"),
        (
            '[groups.g]\nmembers = [{ name = "m", runtime = "claude", price = { input = 1 } }]\n',
            "unknown key(s) in groups.g.members[0].price",
        ),
        (
            '[groups.a]\nmembers = [{ name = "m", runtime = "claude" }]\n'
            '[groups.b]\nmembers = [{ name = "m", runtime = "codex" }]\n',
            "member name 'm' is used twice",
        ),
        ("[roles.implementer]\ngroup = 'nope'\n", "roles.implementer.group: unknown group 'nope'"),
        (
            GROUPS + "[roles.implementer]\ngroup = 'coders'\nruntime = 'codex'\n",
            "roles.implementer sets group and runtime",
        ),
        ("[group_policy.signatures.ghost]\ncredit = ['x']\n", "group_policy.signatures: unknown runtime 'ghost'"),
        (
            "[group_policy.signatures.codex]\nquota = ['x']\n",
            "unknown key(s) in [group_policy.signatures.codex]: quota",
        ),
        ("[group_policy.signatures.codex]\ncredit = ['(unclosed']\n", "is not a valid regular expression"),
        # budget
        ("[budget]\nticket_usd = 0\n", "budget.ticket_usd must be > 0"),
        ("[budget]\nticket_attempts = 0\n", "budget.ticket_attempts must be >= 1"),
        ('[budget]\nrun_usd = "25"\n', "budget.run_usd must be a number"),
        # skills
        ('[skills]\nsources = ["nowhere"]\n', "skills.sources: unknown source 'nowhere'"),
        ("[skills.source.team]\ntrust = 'instructions'\n", "skills.source.team.path is required"),
        ("[skills.source.claude]\ntrust = 'gospel'\n", "skills.source.claude.trust must be one of"),
        ("[skills]\nmax_per_role = 11\n", "skills.max_per_role must be <= 10"),
        ('[skills.pin]\nwizard = ["x"]\n', "skills.pin: unknown role 'wizard'"),
        ('[skills.map]\nmood.happy = ["x"]\n', "skills.map: unknown key 'mood.happy'"),
        ('[skills.map]\nsurface.mobile = ["x"]\n', "skills.map: unknown key 'surface.mobile'"),
        ('[skills.deny]\nskills = ["x"]\n', "unknown key(s) in [skills.deny]: skills"),
        # jev
        ('[jev.weight]\ntriage = "light"\n', "jev.weight: unknown role 'triage'"),
        ('[jev.weight]\nplanner = "huge"\n', "jev.weight.planner must be one of light, standard, heavy"),
        ('[jev]\non_ambiguous = "random"\n', "jev.on_ambiguous must be one of"),
        ('[jev.labels]\n"bug" = { kind = "fix" }\n', "unknown key(s) in jev.labels.bug: kind"),
        ('[jev.labels]\n"bug" = { type = "bugfix" }\n', "jev.labels.bug.type must be one of"),
        ("[jev.templates.a]\nmatch = {}\n", "jev.templates.a.order is required"),
        (
            "[jev.templates.a]\norder = 1\n[jev.templates.b]\norder = 1\n",
            "jev.templates.b.order 1 is already used by a",
        ),
        (
            "[jev.templates.a]\norder = 1\nmatch = { colour = ['x'] }\n",
            "unknown key(s) in jev.templates.a.match: colour",
        ),
        (
            "[jev.templates.a]\norder = 1\nmatch = { risk = ['huge'] }\n",
            "jev.templates.a.match.risk must list values from",
        ),
        (
            "[jev.templates.a]\norder = 1\nany_surface = ['mobile']\n",
            "jev.templates.a.any_surface must list values from",
        ),
        (
            "[jev.templates.a]\norder = 1\ngroups = { implementer = 'ghost' }\n",
            "jev.templates.a.groups.implementer: unknown group",
        ),
        (
            "[jev.templates.a]\norder = 1\npanel_extra = ['reviewer-vibes']\n",
            "jev.templates.a.panel_extra: unknown reviewer",
        ),
        ("[jev.templates.a]\norder = 1\nsignoff = 'council'\n", 'signoff = "council" needs a [council] table'),
        (
            "[jev.templates.a]\norder = 1\nsignoff = 'signer+council'\n",
            'signoff = "signer+council" needs a [council] table',
        ),
        ("[jev.templates.a]\norder = 1\nsignoff = 'owner'\n", "jev.templates.a.signoff must be one of"),
        (
            "[jev.templates.a]\norder = 1\nweight = { triage = 'light' }\n",
            "jev.templates.a.weight: unknown role 'triage'",
        ),
        ("[jev.templates.a]\norder = 1\nskills_max = 11\n", "jev.templates.a.skills_max must be <= 10"),
        (
            "[jev.templates.a]\norder = 1\nmax_cycles = 4\n",
            "jev.templates.a.max_cycles must be <= [defaults] max_cycles (3)",
        ),
        (
            "[jev.templates.a]\norder = 1\nbudget = { usd = 3.5 }\n",
            "jev.templates.a.budget.usd must be <= [budget] ticket_usd",
        ),
        (
            "[jev.templates.a]\norder = 1\nbudget = { attempts = 61 }\n",
            "jev.templates.a.budget.attempts must be <= [budget] ticket_attempts",
        ),
        (
            "[budget]\nticket_usd = 1\n[jev.templates.a]\norder = 1\nbudget = { usd = 1.5 }\n",
            "budget.usd must be <= [budget] ticket_usd (1.0)",
        ),
        ("[jev.templates.a]\norder = 1\nbudget = { usd = 0 }\n", "jev.templates.a.budget.usd must be > 0"),
        (
            "[jev.templates.a]\norder = 1\nupgrade_to = 'ghost'\n",
            "jev.templates.a.upgrade_to: unknown template 'ghost'",
        ),
        (
            "[jev.templates.a]\norder = 1\nupgrade_if = { lines_changed = 5 }\n",
            "jev.templates.a.upgrade_if needs upgrade_to",
        ),
        (
            "[jev.templates.a]\norder = 1\nupgrade_if = { lines_changed = 5 }\nupgrade_to = 'b'\n"
            "[jev.templates.b]\norder = 2\n",
            "jev.templates.a.upgrade_to must name a template with a lower order",
        ),
        (
            "[jev]\ndefault_template = 'ghost'\n[jev.templates.a]\norder = 1\n",
            "jev.default_template: unknown template 'ghost'",
        ),
        # jev engine and decision tables (6.9.2)
        ('[jev.engine]\nfallback_weight = "huge"\n', "jev.engine.fallback_weight must be one of"),
        ("[jev.engine]\nfallback_max_usd = -1\n", "jev.engine.fallback_max_usd must be >= 0"),
        ("[jev.decisions.guess]\n", "jev.decisions: unknown decision 'guess'"),
    ],
)
def test_invalid_extension_config_names_the_problem(tmp_path, text, fragment):
    assert fragment in fails(tmp_path, text)


RULE = '[[jev.decisions.ask-or-proceed.rules]]\nid = "r"\nwhen = {when}\nthen = "ask"\n'
DECISION = """\
[jev.decisions.ask-or-proceed]
semantics = "first-match"
values = ["proceed", "ask"]
default = "ask"
"""


@pytest.mark.parametrize(
    ("extra", "fragment"),
    [
        (
            '[[jev.decisions.ask-or-proceed.rules]]\nid = "r"\nwhen = { colour = ["x"] }\nthen = "ask"\n',
            "unknown key(s) in",
        ),
        ('[[jev.decisions.ask-or-proceed.rules]]\nid = "r"\nwhen = {}\nthen = "maybe"\n', "then 'maybe' is not one of"),
        (
            '[[jev.decisions.ask-or-proceed.rules]]\nid = "r"\nwhen = {}\nthen = "ask"\n'
            '[[jev.decisions.ask-or-proceed.rules]]\nid = "r"\nwhen = {}\nthen = "ask"\n',
            "duplicate rule id 'r'",
        ),
        (
            '[[jev.decisions.ask-or-proceed.rules]]\nid = "r"\nwhen = { body_chars = 40 }\nthen = "ask"\n',
            "body_chars must be a table",
        ),
        (
            '[[jev.decisions.ask-or-proceed.rules]]\nid = "r"\nwhen = { body_chars = { lower = 4 } }\nthen = "ask"\n',
            "lt, le, gt, ge",
        ),
        ('[[jev.decisions.ask-or-proceed.rules]]\nid = "r"\nwhen = { labels = ["q"] }\nthen = "ask"\n', "trust_labels"),
        (
            '[[jev.decisions.ask-or-proceed.rules]]\nid = "r"\nwhen = { text_any = ["urgent"] }\nthen = "ask"\n',
            "text_any",
        ),
        ('[[jev.decisions.ask-or-proceed.rules]]\nwhen = {}\nthen = "ask"\n', "id is required"),
        (RULE.format(when='{ risk = ["huge"] }'), "when.risk must list"),
        (RULE.format(when='{ phase = ["deploy"] }'), "when.phase"),
        (RULE.format(when='{ template = ["lean"] }'), "when.template"),
    ],
)
def test_decision_rules_are_validated(tmp_path, extra, fragment):
    assert fragment in fails(tmp_path, DECISION + extra)


@pytest.mark.parametrize(
    ("old", "new", "fragment"),
    [
        ('default = "ask"', 'default = "never"', "default 'never' is not one of"),
        ('default = "ask"', 'default = "proceed"', "default must not be the least strict value"),
        ('semantics = "first-match"', 'semantics = "vote"', "semantics must be one of"),
        ('values = ["proceed", "ask"]', 'values = ["ask", "ask"]', "values must be unique"),
        ('default = "ask"', 'default = "ask"\nimpact = "safety"', "impact of ask-or-proceed is low"),
        ('default = "ask"', 'default = "ask"\ntie = "first"', "tie applies only to most-specific"),
    ],
)
def test_decision_tables_are_validated(tmp_path, old, new, fragment):
    assert fragment in fails(tmp_path, DECISION.replace(old, new))


SAFETY = """\
[jev.decisions.council-needed]
semantics = "strictest"
values = ["signer", "council", "signer+council"]
default = "council"
"""


def test_safety_tables_reject_llm_fallback_and_weak_defaults(tmp_path):
    assert 'fallback = "llm"' in fails(tmp_path, SAFETY + 'fallback = "llm"\n')
    catch_all = '[[jev.decisions.council-needed.rules]]\nid = "all"\nwhen = {}\nthen = "signer+council"\n'
    assert "less strict than the catch-all" in fails(tmp_path, SAFETY + catch_all)
    text_rule = (
        '[[jev.decisions.council-needed.rules]]\nid = "t"\nwhen = { text_any = ["payments"] }\nthen = "council"\n'
    )
    assert parse_config(tmp_path, SAFETY + text_rule).jev.decisions["council-needed"].rules[0].id == "t"
    weak_text = text_rule.replace('then = "council"', 'then = "signer"')
    assert "text_any rules may only add scrutiny" in fails(tmp_path, SAFETY + weak_text)
    assert parse_config(tmp_path, SAFETY).jev.decisions["council-needed"].fallback == "strict-default"
    assert parse_config(tmp_path, DECISION).jev.decisions["ask-or-proceed"].fallback == "llm"


FAILURE = """\
[jev.decisions.failure-action]
semantics = "first-match"
values = ["retry", "next-member", "wait", "needs-owner"]
default = "needs-owner"
"""


def test_failure_action_must_start_with_the_violation_rule(tmp_path):
    retry = '[[jev.decisions.failure-action.rules]]\nid = "r"\nwhen = {}\nthen = "retry"\n'
    assert "must start with" in fails(tmp_path, FAILURE + retry)
    violation = (
        '[[jev.decisions.failure-action.rules]]\nid = "v"\nwhen = { outcome = ["violation"] }\nthen = "needs-owner"\n'
    )
    assert parse_config(tmp_path, FAILURE + violation + retry).jev.decisions["failure-action"].rules[1].then == "retry"
    assert "must start with" in fails(tmp_path, FAILURE)
    most_specific = FAILURE.replace('"first-match"', '"most-specific"') + violation + retry
    assert 'semantics must be "first-match"' in fails(tmp_path, most_specific)  # a later rule could outrank it
    assert "default must be needs-owner" in fails(
        tmp_path, FAILURE.replace('default = "needs-owner"', 'default = "wait"') + violation
    )


def test_union_decisions_take_lists(tmp_path):
    text = """\
[jev.decisions.review-panel]
semantics = "union"
values = ["reviewer-experience", "reviewer-security"]
default = "reviewer-security"
[[jev.decisions.review-panel.rules]]
id = "panel.tsx"
when = { paths = ["**/*.tsx"] }
then = ["reviewer-experience"]
"""
    rule = parse_config(tmp_path, text).jev.decisions["review-panel"].rules[0]
    assert rule.then == ("reviewer-experience",)


# ---------------------------------------------------------------- council


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ('[council]\ntriggers = ["signer:escalate"]\n', "appeal"),
        ('[council]\ntriggers = ["risk:huge"]\n', "council.triggers: unknown trigger 'risk:huge'"),
        ('[council]\ntriggers = ["moon:full"]\n', "council.triggers: unknown trigger 'moon:full'"),
        ("[council]\nmin_seats = 2\n", "3 <= min_seats <= max_seats <= 7"),
        ("[council]\nmax_seats = 8\n", "3 <= min_seats <= max_seats <= 7"),
        ("[council]\nmin_seats = 5\nmax_seats = 4\n", "3 <= min_seats <= max_seats <= 7"),
        ("[council]\nquorum = 1\n", "2 <= quorum <= min_seats"),
        ("[council]\nquorum = 4\n", "2 <= quorum <= min_seats"),
        ("[council]\nadvisory_seats = 4\n", "council.advisory_seats must be <= 3"),
        ("[council]\nrounds = 3\n", "council.rounds must be <= 2"),
        ('[council]\nmode = "solo"\n', "council.mode must be one of"),
        ('[council]\ntie = "coin"\n', "council.tie must be one of"),
        ('[council]\npick = "vote"\n', "council.pick must be one of"),
        ('[council]\non_unaffordable = "pay"\n', "council.on_unaffordable must be one of"),
        ('[council]\ngroup = "ghost"\n', "council.group: unknown group 'ghost'"),
        ('[council]\ndefault_roster = "ghost"\n', "council.default_roster: unknown roster 'ghost'"),
        ('[council]\nbaseline = ["wizard"]\n', "council.baseline: unknown persona 'wizard'"),
        ("[council.rosters.r]\norder = 1\nrequired = ['wizard']\nlead = 'wizard'\n", "unknown persona 'wizard'"),
        (
            "[council.rosters.r]\norder = 1\nrequired = ['qa-lead']\nlead = 'db-engineer'\n",
            "lead must be one of its required",
        ),
        ("[council.rosters.r]\nrequired = ['qa-lead']\nlead = 'qa-lead'\n", "council.rosters.r.order is required"),
        (
            "[council.rosters.r]\norder = 1\nrequired = ['qa-lead']\nlead = 'qa-lead'\nwhen = { labels = ['x'] }\n",
            "trust_labels",
        ),
        (
            "[council.rosters.r]\norder = 1\nrequired = ['qa-lead']\nlead = 'qa-lead'\nwhen = { moods = ['x'] }\n",
            "unknown key(s)",
        ),
        (
            "[council.rosters.r]\norder = 1\nrequired = ['qa-lead']\nlead = 'qa-lead'\n"
            "when = { surfaces = ['mobile'] }\n",
            "surfaces",
        ),
        (
            "[council.rosters.r]\norder = 1\nrequired = ['qa-lead']\nlead = 'qa-lead'\nwhen = { routes = ['ghost'] }\n",
            "unknown template",
        ),
        (
            "[council]\ndefault_roster = 'r'\n"
            "[council.rosters.r]\norder = 1\nrequired = ['qa-lead']\nlead = 'qa-lead'\n"
            "[council.rosters.s]\norder = 1\nrequired = ['qa-lead']\nlead = 'qa-lead'\n",
            "council.rosters.s.order 1 is already used by r",
        ),
        (
            "[council.rosters.r]\norder = 1\nrequired = ['qa-lead']\nlead = 'qa-lead'\n",
            "council.default_roster: unknown roster 'general'",
        ),
        (GROUPS + "[council.assign]\nqa-lead = ['ghost']\n", "council.assign.qa-lead: unknown member 'ghost'"),
        (GROUPS + "[council.assign]\nwizard = ['oc-free']\n", "council.assign: unknown persona 'wizard'"),
        (
            GROUPS + "[council.assign]\npa = ['oc-free']\nproduct-owner = ['codex-sol']\n",
            "council.assign names product-owner twice",
        ),
    ],
)
def test_council_validation(tmp_path, text, fragment):
    assert fragment in fails(tmp_path, text)


def test_rosters_and_assign_resolve_aliases_to_the_canonical_persona(tmp_path):
    text = (
        GROUPS
        + COUNCIL
        + """\
baseline = ["product-analyst"]
default_roster = "r"
[council.rosters.r]
order = 1
required = ["pa", "qa-lead"]
optional = ["product-analyst", "cost-finops"]
lead = "pa"
[council.assign]
product-analyst = ["oc-free"]
"""
    )
    council = parse_config(tmp_path, text).council
    assert council.baseline == ("product-owner",)
    roster = council.rosters["r"]
    assert roster.required == ("product-owner", "qa-lead") and roster.lead == "product-owner"
    assert roster.optional == ("product-owner", "cost-finops")
    assert council.assign == {"product-owner": ("oc-free",)}


def test_project_persona_files_can_be_named_in_rosters(tmp_path):
    folder = tmp_path / ".forge" / "council" / "personas"
    folder.mkdir(parents=True)
    (folder / "legal-counsel.md").write_text("+++\n+++\n", encoding="utf-8")
    text = (
        "[council]\ndefault_roster = 'r'\n"
        "[council.rosters.r]\norder = 1\nrequired = ['legal-counsel', 'pa']\nlead = 'pa'\n"
    )
    roster = parse_config(tmp_path, text).council.rosters["r"]
    assert roster.required == ("legal-counsel", "product-owner")
    elsewhere = text.replace("[council]\n", "[council]\npersonas_dir = 'x'\n")
    assert "unknown persona 'legal-counsel'" in fails(tmp_path, elsewhere)


def test_template_council_signoff_is_accepted_with_a_council_table(tmp_path):
    text = (
        COUNCIL + GROUPS + "[jev.templates.c]\norder = 0\nsignoff = 'signer+council'\n[jev]\ndefault_template = 'c'\n"
    )
    assert parse_config(tmp_path, text).jev.templates["c"].signoff == "signer+council"


# ---------------------------------------------------------------- connector


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("[connectors.mahmoud-os]\nenabled = true\n", "connectors.mahmoud-os.base_url is required"),
        ('[connectors.mahmoud-os]\nuse = ["groups"]\n', "connectors.mahmoud-os.use must list values from"),
        ("[connectors.mahmoud-os]\ntimeout_seconds = 0\n", "connectors.mahmoud-os.timeout_seconds must be >= 1"),
        ('[connectors.mahmoud-os.jev]\nworkflow_template = { "x" = "ghost" }\n', "unknown template 'ghost'"),
        ("[connectors.mahmoud-os.allowance]\nunits_per_usd = 0\n", "units_per_usd must be >= 1"),
        (
            "[connectors.mahmoud-os.allowance]\nledger = 'x'\n",
            "unknown key(s) in [connectors.mahmoud-os.allowance]: ledger",
        ),
    ],
)
def test_connector_validation(tmp_path, text, fragment):
    assert fragment in fails(tmp_path, text)


def test_connector_defaults(tmp_path):
    mos = parse_config(tmp_path, "[connectors.mahmoud-os]\n").connectors["mahmoud-os"]
    assert mos.enabled is False and mos.token_env == "FORGE_MOS_TOKEN" and mos.timeout_seconds == 10
    assert mos.send_body is False and mos.accept_decisions is True
    assert mos.use == ("jev", "skills", "council-mirror", "escalations", "allowance")

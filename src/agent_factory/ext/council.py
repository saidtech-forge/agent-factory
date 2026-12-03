# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Council deciders (design section 7): the persona library, roster rules by topic, seat assignment with the
independence guard, the cost estimate with trimming, and the pure tally with scoped veto.

Every function here is a pure function of its inputs (the persona library, the council settings snapshot, the
ticket's facts, member health, recorded ballots and the clock); the council runner (`ext.council_run`) records each
result before it is used. Nothing here calls a model.

- P4.1 `load_library()`: built-in personas (package data `council_personas/*.md`) plus project personas read from
  the base branch (`git show origin/<base>:<personas_dir>/<name>.md`), never from a ticket worktree.
- P4.2 `select_roster()`: rosters matched by `when`, union of required seats, surface floor, decisive set, default
  roster fill, `min_seats` / `max_seats`, label seats and the saved roster of an earlier council.
- P4.3 `assign_seats()`: candidates per persona, independence guard on decisive seats, optional distinct providers,
  tier-eligible pool, health, advisory seats for free or light members.
- P4.7 `trim()`: drop advisory, then label, then optional seats until the estimate fits the limit.
- P4.4 `tally()`: required-seat quorum, scoped veto, integer threshold, tie and the SPEC section 5 floor.
"""

from __future__ import annotations

import hashlib
import json
import re
import statistics
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from agent_factory import __version__
from agent_factory.config import ConfigError
from agent_factory.ext import vocab
from agent_factory.ext.settings import CouncilSettings, Member, Roster

PACKAGE = Path(__file__).resolve().parents[1]
BUILTIN_DIR = PACKAGE / "council_personas"
BUILTIN_ROSTERS_FILE = PACKAGE / "council_rosters.toml"
MAX_BODY_BYTES = 16 * 1024
SNAPSHOT_VERSION = 1
_REQUIRED_TEXT = ("name", "title", "mandate")
_REQUIRED_LISTS = ("checks", "evidence", "veto_scope")
_OPTIONAL_LISTS = ("aliases", "decisive_for", "skills")
_PERSONA_KEYS = {*_REQUIRED_TEXT, *_REQUIRED_LISTS, *_OPTIONAL_LISTS}
_LEADING_COMMENT = re.compile(r"\A\s*<!--.*?-->\s*", re.S)
_WORD = re.compile(r"^[a-z][a-z0-9-]*$")
_RESERVED = re.compile(r"^(?:s[0-9]+|r2|advisory[0-9])-")  # seat id prefixes (sitting, round 2, advisory seat)
TIER_RANK = {tier: rank for rank, tier in enumerate(vocab.TIERS)}

# Outcomes of a tally. Words are upper-case letters only, so the tally artifact's first line is a verdict line.
APPROVE, CHANGES, ESCALATE, TIE, NOQUORUM, NOTINDEPENDENT = (
    "APPROVE",
    "CHANGES",
    "ESCALATE",
    "TIE",
    "NOQUORUM",
    "NOTINDEPENDENT",
)
ABSENT, ABSTAIN = "absent", "ABSTAIN"


class CouncilError(Exception):
    """The council cannot be convened for a reason the owner must see (unreadable persona commit, ...)."""


# ---------------------------------------------------------------------------------------------------------------
# P4.1: persona library


@dataclass(frozen=True)
class Persona:
    name: str
    title: str
    mandate: str
    checks: tuple[str, ...]
    evidence: tuple[str, ...]
    veto_scope: tuple[str, ...]
    body: str
    aliases: tuple[str, ...] = ()
    decisive_for: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    source: str = "builtin"
    sha256: str = ""
    path: str = ""

    def meta(self) -> dict[str, Any]:
        """What the route snapshot keeps of a persona (7.3.2): everything but the prompt body."""
        return {
            "title": self.title,
            "mandate": self.mandate,
            "aliases": list(self.aliases),
            "veto_scope": list(self.veto_scope),
            "decisive_for": list(self.decisive_for),
            "skills": list(self.skills),
            "source": self.source,
            "sha256": self.sha256,
            "path": self.path,
        }


@dataclass(frozen=True)
class Library:
    personas: dict[str, Persona]
    aliases: dict[str, str] = field(default_factory=dict)
    base: str | None = None  # commit the project personas were read from (None: built-ins only)

    def resolve(self, name: str) -> str | None:
        return name if name in self.personas else self.aliases.get(name)

    @property
    def scopes(self) -> tuple[str, ...]:
        """The scope vocabulary: the union of every loaded persona's veto scope (7.3.1)."""
        return tuple(dict.fromkeys(scope for p in self.personas.values() for scope in p.veto_scope))

    def floor(self, surfaces: Sequence[str]) -> tuple[str, ...]:
        """Personas whose `decisive_for` meets the ticket's surfaces, in library order."""
        wanted = set(surfaces)
        return tuple(name for name, p in self.personas.items() if wanted & set(p.decisive_for))


def _fail(where: str, message: str) -> ConfigError:
    return ConfigError(Path(where), message)


def parse_persona(text: str, where: str, stem: str, source: str) -> Persona:
    """One persona file: an optional leading HTML comment, a `+++` TOML front matter block, then the prompt body."""
    raw = text.replace("\r\n", "\n")
    lines = _LEADING_COMMENT.sub("", raw, count=1).split("\n")
    if not lines or lines[0].strip() != "+++":
        raise _fail(where, "a persona file starts with a +++ TOML front matter block")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "+++")
    except StopIteration:
        raise _fail(where, "the +++ front matter block is not closed") from None
    try:
        front = tomllib.loads("\n".join(lines[1:end]))
    except tomllib.TOMLDecodeError as exc:
        raise _fail(where, f"malformed front matter: {exc}") from None
    unknown = sorted(set(front) - _PERSONA_KEYS)
    if unknown:
        raise _fail(where, f"unknown front matter key(s): {', '.join(unknown)}")
    for key in _REQUIRED_TEXT:
        if not isinstance(front.get(key), str) or not front[key].strip():
            raise _fail(where, f"{key} must be a non-empty string")
    lists: dict[str, tuple[str, ...]] = {}
    for key in (*_REQUIRED_LISTS, *_OPTIONAL_LISTS):
        value = front.get(key, [] if key in _OPTIONAL_LISTS else None)
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
            raise _fail(where, f"{key} must be a list of non-empty strings")
        if key in _REQUIRED_LISTS and not value:
            raise _fail(where, f"{key} must not be empty")
        lists[key] = tuple(value)
    if front["name"] != stem:
        raise _fail(where, f"name {front['name']!r} must equal the file name {stem!r}")
    if not _WORD.match(stem):
        raise _fail(where, f"persona name {stem!r} must be lower-case words joined by '-'")
    if _RESERVED.match(stem):
        raise _fail(
            where, f"persona name {stem!r} starts with a prefix reserved for seat ids (s<k>-, r2-, advisory<k>-)"
        )
    bad = [s for s in lists["decisive_for"] if s not in vocab.SURFACES]
    if bad:
        raise _fail(where, f"decisive_for must list SPEC surfaces ({', '.join(vocab.SURFACES)}), not {bad[0]!r}")
    for key in ("veto_scope", "aliases"):
        bad = [word for word in lists[key] if not _WORD.match(word)]
        if bad:
            raise _fail(where, f"{key} entries must be lower-case words joined by '-', not {bad[0]!r}")
    body = "\n".join(lines[end + 1 :]).strip()
    if not body:
        raise _fail(where, "the persona prompt body after the front matter is empty")
    if len(body.encode("utf-8")) > MAX_BODY_BYTES:
        raise _fail(where, f"the persona prompt body is larger than {MAX_BODY_BYTES // 1024} KiB")
    return Persona(
        name=stem,
        title=front["title"].strip(),
        mandate=front["mandate"].strip(),
        checks=lists["checks"],
        evidence=lists["evidence"],
        veto_scope=lists["veto_scope"],
        body=body,
        aliases=lists["aliases"],
        decisive_for=lists["decisive_for"],
        skills=lists["skills"],
        source=source,
        sha256=hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        path=where,
    )


def builtin_personas() -> list[Persona]:
    return [
        parse_persona(path.read_text(encoding="utf-8"), str(path), path.stem, "builtin")
        for path in sorted(BUILTIN_DIR.glob("*.md"))
    ]


def build_library(builtins: Sequence[Persona], project: Sequence[Persona], base: str | None = None) -> Library:
    """A project persona with a built-in name replaces it entirely; any other name adds one. Names and aliases are
    unique across the whole library."""
    personas = {p.name: p for p in builtins}
    for persona in project:
        personas[persona.name] = persona
    aliases: dict[str, str] = {}
    for persona in personas.values():
        for alias in persona.aliases:
            if alias in personas or alias in aliases:
                raise _fail(persona.path, f"alias {alias!r} is already a persona name or another persona's alias")
            aliases[alias] = persona.name
    return Library(personas, aliases, base)


def _personas_dir(council: CouncilSettings | None) -> str:
    folder = council.personas_dir if council is not None else ".forge/council/personas"
    return folder.replace("\\", "/").strip("/").removeprefix("./")


def base_commit(cfg: Any) -> str | None:
    """The commit project personas are read from: `origin/<base>`, else the local `<base>` branch (fully qualified
    refs, so a branch or tag named `origin/<base>` cannot shadow them)."""
    from agent_factory.gitops import git

    for ref in (f"refs/remotes/origin/{cfg.base_branch}", f"refs/heads/{cfg.base_branch}"):
        try:
            proc = git(Path(cfg.project_root), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False)
        except OSError:
            return None
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    return None


def project_personas(cfg: Any, commit: str | None, folder: str | None = None) -> list[Persona]:
    """Project persona files as committed at `commit` on the base branch (7.3.1), in `folder` (default: the
    configured `personas_dir`). A ticket branch can neither add nor edit one: the ticket worktree is never read."""
    from agent_factory.gitops import git

    if commit is None:
        return []
    folder = folder or _personas_dir(getattr(cfg, "council", None))
    root = Path(cfg.project_root)
    listing = git(root, "ls-tree", "-z", "--name-only", commit, "--", f"{folder}/", check=False)
    if listing.returncode != 0:
        raise CouncilError(f"cannot list {folder} at {commit[:12]}: {listing.stderr.strip()}")
    out = []
    for name in sorted(item for item in listing.stdout.split("\0") if item):
        path = Path(name)
        if path.suffix != ".md" or path.parent.as_posix() != folder:
            continue
        shown = git(root, "show", f"{commit}:{name}", check=False)
        if shown.returncode != 0:
            raise CouncilError(f"cannot read {name} at {commit[:12]}: {shown.stderr.strip()}")
        out.append(parse_persona(shown.stdout, f"{name}@{commit[:12]}", path.stem, "project"))
    return out


def load_library(
    cfg: Any, commit: str | None = None, *, resolve_base: bool = True, folder: str | None = None
) -> Library:
    """The resolved library: built-ins plus the project's personas at `commit` (default: the base branch head) in
    `folder` (default: the configured `personas_dir`)."""
    if commit is None and resolve_base:
        commit = base_commit(cfg)
    return build_library(builtin_personas(), project_personas(cfg, commit, folder), commit)


# ---------------------------------------------------------------------------------------------------------------
# Settings snapshot (frozen with the route, 7.3.2)


def builtin_rosters() -> dict[str, Roster]:
    from agent_factory.ext.engine import _Reader
    from agent_factory.ext.settings import _roster

    data = tomllib.loads(BUILTIN_ROSTERS_FILE.read_text(encoding="utf-8"))
    reader = _Reader(BUILTIN_ROSTERS_FILE.name)
    return {name: _roster(reader, name, raw, {}, frozenset()) for name, raw in data["council"]["rosters"].items()}


def effective_rosters(council: CouncilSettings) -> tuple[dict[str, Roster], str]:
    """The project's `[council.rosters]`, or the built-in example rosters when it has none (P8)."""
    if council.rosters:
        return dict(council.rosters), "project"
    return builtin_rosters(), "builtin"


def _roster_json(roster: Roster) -> dict[str, Any]:
    return {
        "order": roster.order,
        "required": list(roster.required),
        "optional": list(roster.optional),
        "lead": roster.lead,
        "when": {key: list(value) for key, value in roster.when.items()},
        "trust_labels": roster.trust_labels,
    }


def snapshot_settings(cfg: Any, library: Library | None = None) -> dict[str, Any]:
    """The council part of a route snapshot: roster rules, seat bounds, the pick mode and the persona library
    (names, aliases, veto scopes, `decisive_for`, the base commit and the package version). Persona bodies are read
    from that commit when a seat runs, so editing a persona or a roster never changes a ticket in flight."""
    council: CouncilSettings = cfg.council
    library = library or load_library(cfg)
    rosters, source = effective_rosters(council)
    named = {
        *(p for r in rosters.values() for p in (*r.required, *r.optional, r.lead)),
        *council.baseline,
        *council.assign,
    }
    unknown = sorted(name for name in named if library.resolve(name) is None)
    if unknown:
        raise CouncilError(
            f"council config names personas missing from the library at the base branch: {', '.join(unknown)}"
            " (project personas are read from the base branch; push them first)"
        )
    if council.default_roster not in rosters:
        raise CouncilError(f"default_roster {council.default_roster!r} is not one of the effective rosters")
    snap: dict[str, Any] = {
        "version": SNAPSHOT_VERSION,
        "rosters": {name: _roster_json(roster) for name, roster in sorted(rosters.items())},
        "rosters_source": source,
        "default_roster": council.default_roster,
        "baseline": list(council.baseline),
        "min_seats": council.min_seats,
        "max_seats": council.max_seats,
        "pick": council.pick,
        "personas": {name: p.meta() for name, p in library.personas.items()},
        "persona_base": library.base,
        "personas_dir": _personas_dir(council),
        "package_version": __version__,
    }
    snap["sha256"] = hashlib.sha256(json.dumps(snap, sort_keys=True).encode("utf-8")).hexdigest()
    return snap


def snapshot_or_error(cfg: Any) -> dict[str, Any]:
    """`snapshot_settings`, or `{"error": reason}` when the library or the rosters cannot be resolved: the council
    then fails closed toward the owner with that reason instead of breaking the step that routes the ticket."""
    try:
        return snapshot_settings(cfg)
    except (ConfigError, CouncilError) as exc:
        return {"version": SNAPSHOT_VERSION, "error": str(exc)}


def snapshot_library(cfg: Any, snap: Mapping[str, Any]) -> Library:
    """The library a snapshot recorded, with persona bodies read again from the recorded commit (project personas)
    or the package (built-ins). A persona whose content no longer matches its recorded SHA-256 is refused."""
    try:
        library = load_library(cfg, snap.get("persona_base"), resolve_base=False, folder=snap.get("personas_dir"))
    except ConfigError as exc:
        raise CouncilError(f"persona library of the ticket's snapshot is unreadable: {exc}") from None
    personas = {}
    for name, meta in snap["personas"].items():
        persona = library.personas.get(name)
        if persona is None or persona.sha256 != meta["sha256"]:
            source = meta.get("source", "?")
            raise CouncilError(
                f"persona {name} ({source}) changed since the ticket was routed; run forge reroute to re-resolve it"
            )
        personas[name] = persona
    aliases = {alias: name for name, meta in snap["personas"].items() for alias in meta.get("aliases", [])}
    return Library(personas, aliases, snap.get("persona_base"))


def rosters_of(snap: Mapping[str, Any]) -> list[Roster]:
    out = [
        Roster(
            name=name,
            order=raw["order"],
            required=tuple(raw["required"]),
            lead=raw["lead"],
            optional=tuple(raw["optional"]),
            when={key: tuple(value) for key, value in raw["when"].items()},
            trust_labels=raw["trust_labels"],
        )
        for name, raw in snap["rosters"].items()
    ]
    return sorted(out, key=lambda roster: roster.order)


# ---------------------------------------------------------------------------------------------------------------
# P4.2: roster selection by topic


@dataclass(frozen=True)
class RosterFacts:
    risk: str
    surfaces: tuple[str, ...] = ()
    type: str = "feature"
    labels: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    route: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "risk": self.risk,
            "surfaces": list(self.surfaces),
            "type": self.type,
            "labels": list(self.labels),
            "paths": list(self.paths),
            "route": self.route,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RosterFacts:
        return cls(
            risk=data["risk"],
            surfaces=tuple(data.get("surfaces") or ()),
            type=data.get("type") or "feature",
            labels=tuple(data.get("labels") or ()),
            paths=tuple(data.get("paths") or ()),
            route=data.get("route"),
        )


@dataclass(frozen=True)
class Saved:
    """The roster of an earlier council of the same ticket, by seat class (7.3.2 "Snapshot and saved roster")."""

    required: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()
    label: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, list[str]]:
        return {"required": list(self.required), "optional": list(self.optional), "label": list(self.label)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> Saved | None:
        if not data:
            return None
        return cls(tuple(data.get("required") or ()), tuple(data.get("optional") or ()), tuple(data.get("label") or ()))


@dataclass(frozen=True)
class RosterPick:
    source: str  # rules | default
    rosters: tuple[str, ...]
    fired: dict[str, tuple[str, ...]]
    required: tuple[str, ...]
    decisive: tuple[str, ...]
    candidates: tuple[str, ...]  # optional candidates in fill order
    picked: tuple[str, ...]  # optional seats: the kept saved ones, then the fill-up picks
    label_rosters: tuple[str, ...] = ()
    label_seats: tuple[str, ...] = ()
    skipped: tuple[tuple[str, str], ...] = ()
    error: str | None = None
    kept: tuple[str, ...] = ()  # saved optional seats of an earlier council (never dropped by the fill-up count)

    @property
    def deciding(self) -> tuple[str, ...]:
        return (*self.required, *self.picked, *self.label_seats)

    @property
    def open_places(self) -> int:
        """Fill-up places the rules (or the router, `pick = "agent"`) choose; kept saved seats are not among them."""
        return len(self.picked) - len(self.kept)

    @property
    def fill_candidates(self) -> tuple[str, ...]:
        return tuple(p for p in self.candidates if p not in self.kept)

    def saved(self) -> Saved:
        return Saved(self.required, self.picked, self.label_seats)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "rosters": list(self.rosters),
            "fired": {name: list(keys) for name, keys in self.fired.items()},
            "required": list(self.required),
            "decisive": list(self.decisive),
            "candidates": list(self.candidates),
            "picked": list(self.picked),
            "label_rosters": list(self.label_rosters),
            "label_seats": list(self.label_seats),
            "skipped": [list(pair) for pair in self.skipped],
            "error": self.error,
            "kept": list(self.kept),
        }


def _fired(roster: Roster, facts: RosterFacts) -> tuple[str, ...]:
    """The `when` keys (other than `labels`) of a roster that hit the ticket. Any one hit matches the roster."""
    from agent_factory.gitops import path_matches

    keys = []
    when = roster.when
    if set(when.get("surfaces", ())) & set(facts.surfaces):
        keys.append("surfaces")
    if facts.type in when.get("types", ()):
        keys.append("types")
    if facts.risk in when.get("risks", ()):
        keys.append("risks")
    if facts.route is not None and facts.route in when.get("routes", ()):
        keys.append("routes")
    if when.get("paths") and any(path_matches(path, list(when["paths"])) for path in facts.paths):
        keys.append("paths")
    return tuple(keys)


def _unique(items: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


def select_roster(
    snap: Mapping[str, Any],
    library: Library,
    facts: RosterFacts,
    *,
    saved: Saved | None = None,
    picks: Sequence[str] | None = None,
) -> RosterPick:
    """7.3.2 steps 1-7, on the snapshot's rules. `saved` is the roster of an earlier council of the ticket (its
    seats keep their class); `picks` are the router's choice among the optional candidates (`pick = "agent"`),
    used only when it names exactly the open places from the candidates."""
    rosters = rosters_of(snap)
    by_name = {roster.name: roster for roster in rosters}
    fired = {roster.name: keys for roster in rosters if (keys := _fired(roster, facts))}
    matched = [roster for roster in rosters if roster.name in fired]
    default = by_name[snap["default_roster"]]
    base = matched or [default]
    source = "rules" if matched else "default"
    floor = library.floor(facts.surfaces)
    saved = saved or Saved()
    required = _unique([*(p for r in base for p in r.required), *snap["baseline"], *floor, *saved.required])
    decisive = floor or _unique([r.lead for r in base])
    min_seats, max_seats = snap["min_seats"], snap["max_seats"]
    n = max(min_seats, len(required))
    names = [r.name for r in base]
    common: dict[str, Any] = {"source": source, "rosters": tuple(names), "fired": fired, "decisive": decisive}
    if len(required) > max_seats:
        error = f"council roster needs {len(required)} seats, max_seats = {max_seats}"
        return RosterPick(required=required, candidates=(), picked=(), error=error, **common)
    pool = [*saved.optional, *(p for r in base for p in r.optional), *default.required, *default.optional]
    candidates = tuple(p for p in _unique(pool) if p not in required)
    if len(required) + len(candidates) < min_seats:
        error = f"council roster below min_seats ({len(required) + len(candidates)} personas, min_seats = {min_seats})"
        return RosterPick(required=required, candidates=candidates, picked=(), error=error, **common)
    # saved optional seats rejoin ahead of any new candidate and are kept whatever the fill-up count: they drop
    # only by the rules of their class (unseatable, cost), so a later council's bounds apply to the merged roster
    kept = tuple(p for p in _unique(saved.optional) if p not in required)
    fill = tuple(p for p in candidates if p not in kept)
    open_places = max(0, n - len(required) - len(kept))
    chosen = fill[:open_places]
    if picks is not None and len(picks) == open_places and len(set(picks)) == len(picks):
        if all(pick in fill for pick in picks):
            chosen = tuple(picks)
    chosen = (*kept, *chosen)
    if len(required) + len(chosen) > max_seats:
        error = f"council roster needs {len(required) + len(chosen)} seats, max_seats = {max_seats}"
        return RosterPick(required=required, candidates=candidates, picked=chosen, error=error, kept=kept, **common)
    seated = {*required, *chosen}
    label_rosters = [
        roster
        for roster in rosters
        if roster.trust_labels and roster.name not in fired and set(roster.when.get("labels", ())) & set(facts.labels)
    ]
    label_pool = _unique([*saved.label, *(p for r in label_rosters for p in r.required)])
    label_seats, skipped = [], []
    for persona in label_pool:
        if persona in seated:
            continue
        if len(seated) >= max_seats:
            skipped.append((persona, "max_seats"))
            continue
        label_seats.append(persona)
        seated.add(persona)
    return RosterPick(
        required=required,
        candidates=candidates,
        picked=chosen,
        label_rosters=tuple(r.name for r in label_rosters),
        label_seats=tuple(label_seats),
        skipped=tuple(skipped),
        kept=kept,
        **common,
    )


# ---------------------------------------------------------------------------------------------------------------
# P4.3: seat assignment


@dataclass(frozen=True)
class Ident:
    """Who a member is for the independence guard (7.3.4): runtime adapter, effective model and profile."""

    runtime: str
    model: str
    profile: str
    provider: str = ""

    def key(self) -> tuple[str, str, str]:
        return self.runtime, self.model, self.profile


@dataclass(frozen=True)
class Seat:
    seat: str
    persona: str
    kind: str  # required | optional | label | advisory
    decisive: bool
    member: Member
    pool: tuple[Member, ...] = ()  # the member first, then fallbacks for infra failures (same tier)

    @property
    def advisory(self) -> bool:
        return self.kind == "advisory"

    @property
    def required(self) -> bool:
        return self.kind == "required"

    def to_dict(self) -> dict[str, Any]:
        return {
            "seat": self.seat,
            "persona": self.persona,
            "kind": self.kind,
            "decisive": self.decisive,
            "member": self.member.name,
            "pool": [m.name for m in self.pool],
        }


@dataclass(frozen=True)
class Seating:
    seats: tuple[Seat, ...] = ()
    skipped: tuple[tuple[str, str], ...] = ()
    wait_until: datetime | None = None
    error: str | None = None

    @property
    def deciding(self) -> tuple[Seat, ...]:
        return tuple(seat for seat in self.seats if not seat.advisory)


def advisory_only(member: Member) -> bool:
    """A free or light member may only take advisory seats (owner decision D3)."""
    return member.tier == "light" or member.cost_rank == 0


def seat_candidates(
    council: CouncilSettings, persona: str, members: Mapping[str, Member], group: Sequence[Member]
) -> list[Member]:
    """The persona's `[council.assign]` members in order, then the council group's members not already listed."""
    listed = [members[name] for name in council.assign.get(persona, ()) if name in members]
    names = {m.name for m in listed}
    return [*listed, *(m for m in group if m.name not in names)]


def _healthy(member: Member, health: Mapping[str, Mapping[str, Any]], now: datetime) -> tuple[str, datetime | None]:
    from agent_factory.ext.groups import _health_state

    return _health_state(health.get(member.name), now)


def assign_seats(
    council: CouncilSettings,
    pick: RosterPick,
    *,
    members: Mapping[str, Member],
    group: Sequence[Member],
    identity: Callable[[Member], Ident],
    implementer: Ident | None,
    high_risk: bool,
    weight: str,
    health: Mapping[str, Mapping[str, Any]],
    now: datetime,
) -> Seating:
    """7.3.3: for each persona (decisive first, then required, optional and label seats) the first healthy member of
    its tier-eligible pool. The guard and the provider rule filter candidates whether healthy or not; a cooling
    member of the top tier makes a required seat wait instead of falling to a weaker tier."""
    decisive = set(pick.decisive)
    kinds = {p: "label" for p in pick.label_seats} | {p: "optional" for p in pick.picked}
    kinds |= {p: "required" for p in pick.required}
    order = [p for p in pick.deciding if p in decisive] + [p for p in pick.deciding if p not in decisive]
    seats: list[Seat] = []
    skipped: list[tuple[str, str]] = []
    errors: list[str] = []
    waits: list[datetime] = []
    providers = {implementer.provider} if implementer is not None and council.require_distinct_providers else set()
    for persona in order:
        guarded = high_risk and persona in decisive and not council.allow_implementer_model
        eligible, why = [], []
        for member in seat_candidates(council, persona, members, group):
            ident = identity(member)
            if advisory_only(member):
                why.append(f"{member.name}: advisory only")
            elif guarded and implementer is not None and ident.key() == implementer.key():
                why.append(f"{member.name}: same runtime, model and profile as the implementer")
            elif council.require_distinct_providers and ident.provider in providers:
                why.append(f"{member.name}: provider {ident.provider} already used")
            else:
                eligible.append(member)
        if weight == "heavy" and eligible:
            top = max(TIER_RANK[m.tier] for m in eligible)
            why += [f"{m.name}: below the heavy tier" for m in eligible if TIER_RANK[m.tier] != top]
            eligible = [m for m in eligible if TIER_RANK[m.tier] == top]
        healthy, cooling = [], []
        for member in eligible:
            state, until = _healthy(member, health, now)
            if state == "ok":
                healthy.append(member)
            else:
                why.append(f"{member.name}: {state}")
                if until is not None:
                    cooling.append(until)
        kind = kinds[persona]
        if healthy:
            # distinct providers: a fallback could land on another seat's provider, so the seat has none (an infra
            # failure leaves it absent and the quorum and required-seat rules decide)
            fallbacks = (healthy[0],) if council.require_distinct_providers else tuple(healthy)
            seats.append(Seat(persona, persona, kind, persona in decisive, healthy[0], fallbacks))
            providers.add(identity(healthy[0]).provider)
            continue
        reason = "; ".join(why) or "no candidate member"
        if kind != "required":
            skipped.append((persona, reason))
        elif cooling:
            waits.append(min(cooling))
        else:
            errors.append(f"council cannot seat required persona {persona}: {reason}")
    if errors:
        return Seating(tuple(seats), tuple(skipped), error=errors[0])
    if waits:
        return Seating(tuple(seats), tuple(skipped), wait_until=min(waits))
    if len(seats) < council.quorum:
        return Seating(tuple(seats), tuple(skipped), error="council cannot seat a quorum")
    seats += _advisory(council, pick, seats, members, group, health, now)
    return Seating(tuple(seats), tuple(skipped))


def _advisory(
    council: CouncilSettings,
    pick: RosterPick,
    deciding: Sequence[Seat],
    members: Mapping[str, Member],
    group: Sequence[Member],
    health: Mapping[str, Mapping[str, Any]],
    now: datetime,
) -> list[Seat]:
    """Advisory seats (D3): free or light members only, in policy order; each takes an optional candidate that was
    not seated, then a decisive persona. They are exempt from the guard and the tier filter."""
    if council.advisory_seats <= 0:
        return []
    seated = {seat.persona for seat in deciding}
    personas = [p for p in pick.candidates if p not in seated] + list(pick.decisive)
    pool: list[Member] = []
    for persona in (*pick.deciding, *pick.candidates):
        for member in seat_candidates(council, persona, members, group):
            if advisory_only(member) and member not in pool and _healthy(member, health, now)[0] == "ok":
                pool.append(member)
    if not pool:
        return []
    if not personas:
        return []
    out = []
    for k in range(1, council.advisory_seats + 1):
        persona = personas[(k - 1) % len(personas)]  # advisory seats may share a persona with each other
        member = pool[(k - 1) % len(pool)]
        out.append(Seat(f"advisory{k}-{persona}", persona, "advisory", False, member, (member,)))
    return out


# ---------------------------------------------------------------------------------------------------------------
# P4.7: cost estimate and trimming


def member_estimate(rows: Sequence[Mapping[str, Any]], member: str, reserve: float) -> float:
    """`e(member)`: the median cost of the member's last five priced council attempts, else the reserve (7.6)."""
    priced = [
        float(row["cost_usd"])
        for row in rows
        if row.get("role") == "council"
        and row.get("member") == member
        and row.get("cost_usd") is not None
        and row.get("cost_source") in ("reported", "priced")
    ]
    return round(statistics.median(priced[-5:]), 6) if len(priced) >= 5 else reserve


def estimate(seats: Sequence[Seat], cost: Callable[[Member], float], rounds: int, router: float = 0.0) -> float:
    return round(rounds * sum(cost(seat.member) for seat in seats) + router, 6)


@dataclass(frozen=True)
class Trim:
    seats: tuple[Seat, ...]
    dropped: tuple[str, ...]
    estimate: float
    limit: float
    affordable: bool


def trim(
    seats: Sequence[Seat], cost: Callable[[Member], float], rounds: int, limit: float, quorum: int, router: float = 0.0
) -> Trim:
    """Drop advisory seats (last first), then label seats, then optional seats, recomputing after each drop. Required
    seats never drop, and trimming stops before the deciding seats fall below `quorum`."""
    kept = list(seats)
    dropped: list[str] = []
    total = estimate(kept, cost, rounds, router)
    for kind in ("advisory", "label", "optional"):
        for seat in reversed([s for s in kept if s.kind == kind]):
            if total <= limit:
                break
            deciding = sum(1 for s in kept if not s.advisory)
            if kind != "advisory" and deciding - 1 < quorum:
                break
            kept.remove(seat)
            dropped.append(seat.seat)
            total = estimate(kept, cost, rounds, router)
    return Trim(tuple(kept), tuple(dropped), total, round(limit, 6), total <= limit)


# ---------------------------------------------------------------------------------------------------------------
# P4.4: tally


@dataclass(frozen=True)
class Ballot:
    """One seat's recorded ballot, with the seat facts the tally needs (so the tally stays pure)."""

    seat: str
    persona: str
    verdict: str  # APPROVE | CHANGES | ESCALATE | ABSTAIN | absent
    scope: tuple[str, ...] = ()
    veto_scope: tuple[str, ...] = ()
    required: bool = False
    advisory: bool = False
    independent: bool = False
    note: str = ""


@dataclass(frozen=True)
class Rule:
    quorum: int = 2
    threshold: tuple[int, int] = (2, 3)
    scoped_veto: bool = True
    spec_floor: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "quorum": self.quorum,
            "threshold": list(self.threshold),
            "scoped_veto": self.scoped_veto,
            "spec_floor": self.spec_floor,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Rule:
        return cls(data["quorum"], tuple(data["threshold"]), data["scoped_veto"], data["spec_floor"])


@dataclass(frozen=True)
class Tally:
    outcome: str
    counts: dict[str, int]
    veto: dict[str, str]  # seat -> in-scope | out-of-scope | none
    dissent: tuple[str, ...]  # seats whose ballot differs from the outcome, or whose veto was downgraded
    reason: str = ""


def veto_of(ballot: Ballot, scoped_veto: bool) -> str:
    """`in-scope` when a CHANGES / ESCALATE scope meets the persona's veto scope, `out-of-scope` otherwise."""
    if ballot.verdict not in (CHANGES, ESCALATE):
        return "none"
    if not scoped_veto:
        return "none"
    return "in-scope" if set(ballot.scope) & set(ballot.veto_scope) else "out-of-scope"


def tally(ballots: Sequence[Ballot], rule: Rule) -> Tally:
    """7.5 rules 1-7, advisory ballots never counted. The threshold is compared in integers."""
    deciding = [b for b in ballots if not b.advisory]
    veto = {b.seat: veto_of(b, rule.scoped_veto) for b in ballots}
    approve = sum(1 for b in deciding if b.verdict == APPROVE)
    in_escalate = sum(1 for b in deciding if b.verdict == ESCALATE and veto[b.seat] == "in-scope")
    in_changes = sum(1 for b in deciding if b.verdict == CHANGES and veto[b.seat] == "in-scope")
    objections = sum(1 for b in deciding if b.verdict in (CHANGES, ESCALATE))
    changes = objections - in_escalate  # out-of-scope (or unscoped) ESCALATEs are downgraded to CHANGES
    counts = {
        "approve": approve,
        "changes": changes,
        "escalate": in_escalate,
        "abstain": sum(1 for b in deciding if b.verdict == ABSTAIN),
        "absent": sum(1 for b in deciding if b.verdict == ABSENT),
        "vetoes": in_escalate + in_changes,
        "outofscope": sum(1 for b in deciding if veto[b.seat] == "out-of-scope"),
        "quorum": rule.quorum,
        "seats": len(deciding),
        "advisory": sum(1 for b in ballots if b.advisory),
    }
    voters = approve + changes + in_escalate
    n, d = rule.threshold
    missing = [b.persona for b in deciding if b.required and b.verdict in (ABSENT, ABSTAIN)]
    if missing:
        outcome, reason = NOQUORUM, f"required seat {missing[0]} did not vote"
    elif voters < rule.quorum:
        outcome, reason = NOQUORUM, f"{voters} valid ballots, quorum = {rule.quorum}"
    elif in_escalate:
        outcome, reason = ESCALATE, "in-scope ESCALATE veto"
    elif in_changes:
        outcome, reason = CHANGES, "in-scope CHANGES veto"
    elif approve * d >= n * voters:
        if rule.spec_floor and not any(b.verdict == APPROVE and b.independent for b in deciding):
            outcome, reason = NOTINDEPENDENT, "no SPEC §5-independent approval"
        else:
            outcome, reason = APPROVE, f"{approve} of {voters} approve (threshold {n}/{d})"
    elif changes * d >= n * voters:
        outcome, reason = CHANGES, f"{changes} of {voters} ask for changes (threshold {n}/{d})"
    else:
        outcome, reason = TIE, f"{approve} approve, {changes} changes: neither reaches {n}/{d}"
    expected = {NOTINDEPENDENT: APPROVE, TIE: None, NOQUORUM: None}.get(outcome, outcome)
    dissent = tuple(
        b.seat
        for b in deciding
        if b.verdict not in (ABSENT, ABSTAIN) and (b.verdict != expected or veto[b.seat] == "out-of-scope")
    )
    return Tally(outcome, counts, veto, dissent, reason)


def verdict_line(result: Tally, rosters: Sequence[str]) -> str:
    c = result.counts
    keys = (
        "approve",
        "changes",
        "escalate",
        "abstain",
        "absent",
        "vetoes",
        "outofscope",
        "quorum",
        "seats",
        "advisory",
    )
    fields = " ".join(f"{key}={c[key]}" for key in keys)
    return f"VERDICT: {result.outcome} {fields} roster={','.join(rosters) or 'none'}"

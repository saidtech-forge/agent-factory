# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Skill search (design section 8): index `SKILL.md` files, rank them for a role and ticket, deliver them per runtime.

- S1 index: `scan()` walks every configured source with a restricted frontmatter reader (standard library only);
  `ensure_index()` stores the rows in `skills_index`. Duplicate names resolve by the order of `[skills] sources`.
- S2 ranker: `rank()` is pure and integer-valued, so ties are exact; every score carries its reasons.
- S3 delivery: `plan_delivery()` decides per attempt which skills go into the prompt (instructions or a fenced data
  block, within the size caps) and which a runtime loads natively (Hermes `--skills`, opt-in). Nothing is ever
  written into the worktree or the project checkout.
- S4 recording: `select()` writes `skills-<role>-<cycle>.md` and the `skills.selected` event; `agent.run_role`
  records `attempt_skills` rows per attempt. `forge skills index|search|show|lock`.
- S5 re-rank: an optional `skill-ranker` agent may only subset and reorder the deterministic candidates.
- S6 lock: `.forge/skills.lock` pins name -> sha256; a changed locked skill is excluded and reported.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import secrets
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_factory.ext import vocab
from agent_factory.ext.settings import SkillsSettings
from agent_factory.roles import runtime_identity, skills_section

MAX_FILE_BYTES = 256 * 1024
SCORE_PIN, SCORE_MAP = 100, 40
WEIGHT_NAME, WEIGHT_TAG, WEIGHT_DESCRIPTION = 8, 3, 1
REQUEST_CAP = 10  # request-body tokens add at most this many points per skill (design 8.4)
REQUEST_CHARS = 4_000  # characters of the request body that join the query
LOCK_RELPATH = Path(".forge") / "skills.lock"
SKILL_FILE = "SKILL.md"
NAME = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_WORD = re.compile(r"[a-z0-9]+")
_PRUNE = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv"})
STOP_WORDS = frozenset(
    """
    about above after again against all also and any are because been before being below between both but can could
    did does doing done down during each few for from further had has have having her here hers him his how into its
    itself just more most must not now off once only other our ours out over own same she should skill skills some
    such than that the their theirs them then there these they this those through too under until upon use used uses
    using very via was were what when where which while who whom why will with would you your yours
    """.split()
)

DELIVERY_PROMPT, DELIVERY_DATA, DELIVERY_NATIVE = "prompt", "data", "native"


# ---------------------------------------------------------------------------------------------------------------
# S1: sources, frontmatter, index


@dataclass(frozen=True)
class Skill:
    name: str
    source: str
    path: str
    description: str
    sha256: str
    size: int
    mtime: str
    trust: str = "reference"
    tags: tuple[str, ...] = ()
    related: tuple[str, ...] = ()
    shadowed_by: str | None = None

    def row(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "source": self.source,
            "path": self.path,
            "description": self.description,
            "tags": json.dumps(list(self.tags)),
            "related": json.dumps(list(self.related)),
            "sha256": self.sha256,
            "size": self.size,
            "mtime": self.mtime,
            "shadowed_by": self.shadowed_by,
        }


@dataclass(frozen=True)
class Scan:
    skills: tuple[Skill, ...]
    warnings: tuple[str, ...]
    roots: tuple[tuple[str, str | None], ...]

    @property
    def digest(self) -> str:
        """Identity of the index content: every row plus the source roots it came from."""
        payload = json.dumps([[s.row() | {"trust": s.trust} for s in self.skills], self.roots], sort_keys=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def settings_of(cfg: Any) -> SkillsSettings:
    """`[skills]` of a config; a config object without the field (built in code) has skill search disabled."""
    found = getattr(cfg, "skills", None)
    return found if isinstance(found, SkillsSettings) else SkillsSettings(enabled=False)


def hermes_home() -> Path:
    if os.environ.get("HERMES_HOME"):
        return Path(os.environ["HERMES_HOME"])
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "hermes"
    return Path.home() / ".hermes"


def _builtin_root(name: str, project_root: Path) -> Path | None:
    home = Path.home()
    codex_home = Path(os.environ["CODEX_HOME"]) if os.environ.get("CODEX_HOME") else home / ".codex"
    return {
        "project": project_root / ".forge" / "skills",
        "project-claude": project_root / ".claude" / "skills",
        "claude": home / ".claude" / "skills",
        "agents": home / ".agents" / "skills",
        "hermes": hermes_home() / "skills",
        "codex": codex_home / "skills",
        "opencode": home / ".config" / "opencode" / "skill",
    }.get(name)  # mahmoud-os is served by the connector (task M3), never from a directory


def source_root(cfg: Any, name: str) -> Path | None:
    if name == "mahmoud-os":
        return connector_cache(cfg)
    configured = settings_of(cfg).source.get(name)
    project_root = Path(cfg.project_root)
    if configured is not None and configured.path:
        path = Path(configured.path).expanduser()
        return path if path.is_absolute() else project_root / path
    return _builtin_root(name, project_root)


def connector_cache(cfg: Any) -> Path | None:
    """The `mahmoud-os` source: the local copy the connector keeps (task M3), only while the connector is enabled
    with `skills` in `use`. A disabled connector's old copy is never read."""
    found = (getattr(cfg, "connectors", None) or {}).get("mahmoud-os")
    if found is None or not found.enabled or "skills" not in found.use:
        return None
    return Path(cfg.project_root).joinpath(*vocab.MOS_SKILLS_CACHE)


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def _scalar_or_list(value: str) -> str | list[str]:
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        return [_unquote(item) for item in value[1:-1].split(",") if _unquote(item)]
    return _unquote(value)


def split_frontmatter(text: str) -> tuple[list[str] | None, str]:
    """(frontmatter lines or None, body). The frontmatter is the block between a leading `---` and the next one."""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        return None, text
    for end in range(1, len(lines)):
        if lines[end].strip() in ("---", "..."):
            return lines[1:end], "\n".join(lines[end + 1 :])
    return None, text


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def parse_frontmatter(text: str) -> dict[str, Any]:
    """The restricted subset of YAML that skill files use (design 8.3): top-level `key: value` scalars (quoted or
    plain, `>`/`|` blocks folded), inline `[a, b]` or block `- a` lists, and `metadata.<tool>.tags` /
    `metadata.<tool>.related_skills`. Everything else is ignored, never evaluated."""
    lines, _ = split_frontmatter(text)
    out: dict[str, Any] = {}
    if lines is None:
        return out
    tags: list[str] = []
    related: list[str] = []
    stack: list[tuple[int, str]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "\t" in line[: len(line) - len(line.lstrip())]:
            continue
        indent = _indent(line)
        match = re.match(r"^([A-Za-z0-9_.-]+):(?:\s+(.*))?$", stripped)
        if not match:
            continue
        while stack and stack[-1][0] >= indent:
            stack.pop()
        key, raw = match.group(1), (match.group(2) or "").strip()
        path = [k for _, k in stack] + [key]
        value: str | list[str]
        if raw in (">", ">-", ">+", "|", "|-", "|+"):
            block: list[str] = []
            while i < len(lines) and (not lines[i].strip() or _indent(lines[i]) > indent):
                block.append(lines[i].strip())
                i += 1
            value = (" " if raw.startswith(">") else "\n").join(part for part in block if part).strip()
        elif raw:
            value = _scalar_or_list(raw if raw.startswith(("'", '"')) else raw.split(" #", 1)[0])
        else:
            items: list[str] = []
            while i < len(lines) and lines[i].strip().startswith("- ") and _indent(lines[i]) >= indent:
                items.append(_unquote(lines[i].strip()[2:]))
                i += 1
            if items:
                value = items
            else:
                stack.append((indent, key))
                continue
        if len(path) == 1:
            if key in ("tags", "related_skills"):
                (tags if key == "tags" else related).extend(value if isinstance(value, list) else [value])
            elif isinstance(value, str):
                out[key] = value
        elif len(path) == 3 and path[0] == "metadata" and path[2] in ("tags", "related_skills"):
            (tags if path[2] == "tags" else related).extend(value if isinstance(value, list) else [value])
    out["tags"] = list(dict.fromkeys(t for t in tags if t))
    out["related_skills"] = list(dict.fromkeys(r for r in related if r))
    return out


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def _skill_files(root: Path, warnings: list[str], source: str) -> list[Path]:
    found: list[Path] = []
    for folder, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(folder)
        for name in list(dirnames):
            sub = here / name
            if name in _PRUNE:
                dirnames.remove(name)
            elif (sub.is_symlink() or getattr(sub, "is_junction", lambda: False)()) and not _inside(sub, root):
                warnings.append(f"{source}: skipped {sub} (links outside the source root)")
                dirnames.remove(name)
        found += [here / name for name in filenames if name == SKILL_FILE]
    return sorted(found)


def read_skill(path: Path, root: Path) -> tuple[bytes | None, str]:
    """Raw bytes of a skill file, or (None, reason) when it may not be indexed or delivered. Containment is checked
    on the resolved path every time, so a file or any parent folder replaced by a link after indexing is refused."""
    if not _inside(path, root):
        return None, "links outside the source root"
    try:
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            return None, f"larger than {MAX_FILE_BYTES // 1024} KiB ({size} bytes)"
        data = path.read_bytes()
    except OSError as exc:
        return None, f"unreadable ({exc.strerror or exc})"
    if len(data) > MAX_FILE_BYTES:
        return None, f"larger than {MAX_FILE_BYTES // 1024} KiB ({len(data)} bytes)"
    if b"\x00" in data:
        return None, "binary file"
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return None, "binary file (not UTF-8)"
    return data, ""


def scan(cfg: Any) -> Scan:
    """Walk every configured source (read-only). Skipped files become warnings; shadowed copies stay as rows."""
    settings = settings_of(cfg)
    skills: list[Skill] = []
    warnings: list[str] = []
    winners: dict[str, str] = {}
    roots: list[tuple[str, str | None]] = []
    for source in settings.sources:
        root = source_root(cfg, source)
        roots.append((source, str(root) if root else None))
        if root is None or not root.is_dir():
            continue
        trust = settings.source[source].trust
        seen: set[str] = set()
        for path in _skill_files(root, warnings, source):
            data, reason = read_skill(path, root)
            if data is None:
                warnings.append(f"{source}: skipped {path} ({reason})")
                continue
            meta = parse_frontmatter(data.decode("utf-8"))
            name = str(meta.get("name") or "").strip()
            if not name:
                warnings.append(f"{source}: skipped {path} (no `name` in the frontmatter)")
                continue
            if not NAME.match(name):
                warnings.append(f"{source}: skipped {path} (name {name[:60]!r} is not a lower-case skill id)")
                continue
            if name in seen:
                warnings.append(f"{source}: skipped {path} (duplicate name {name!r} in the same source)")
                continue
            seen.add(name)
            stamp = datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat(timespec="seconds")
            skills.append(
                Skill(
                    name=name,
                    source=source,
                    path=str(path),
                    description=" ".join(str(meta.get("description") or "").split())[:1000],
                    sha256=hashlib.sha256(data).hexdigest(),
                    size=len(data),
                    mtime=stamp,
                    trust=trust,
                    tags=tuple(meta.get("tags") or ()),
                    related=tuple(meta.get("related_skills") or ()),
                    shadowed_by=winners.get(name),
                )
            )
            winners.setdefault(name, source)
    return Scan(tuple(skills), tuple(warnings), tuple(roots))


def from_rows(cfg: Any, rows: Sequence[Mapping[str, Any]]) -> list[Skill]:
    """Index rows back to skills, with the trust the config gives each source now; rows of a source no longer in
    `[skills] sources` are left out until the next scan drops them."""
    settings = settings_of(cfg)
    out = []
    for row in rows:
        source = settings.source.get(row["source"])
        if source is None or row["source"] not in settings.sources:
            continue
        out.append(
            Skill(
                name=row["name"],
                source=row["source"],
                path=row["path"],
                description=row.get("description") or "",
                sha256=row["sha256"],
                size=int(row.get("size") or 0),
                mtime=row.get("mtime") or "",
                trust=source.trust,
                tags=tuple(json.loads(row.get("tags") or "[]")),
                related=tuple(json.loads(row.get("related") or "[]")),
                shadowed_by=row.get("shadowed_by"),
            )
        )
    return out


def ensure_index(cfg: Any, store: Any, *, rescan: bool = False) -> list[Skill]:
    """The indexed skills. Scans when asked to (`forge skills index`, `forge run` preflight) or when the project
    was never indexed; rewrites `skills_index` only when the content changed."""
    last = store.events(None, "skills.indexed")
    if rescan or not last:
        result = scan(cfg)
        if not last or last[-1]["data"].get("digest") != result.digest:
            data = {
                "digest": result.digest,
                "skills": len(result.skills),
                "shadowed": sum(1 for s in result.skills if s.shadowed_by),
                "warnings": list(result.warnings),
            }
            store.replace_skills_index([s.row() for s in result.skills], data)
    return from_rows(cfg, store.skills_index())


# ---------------------------------------------------------------------------------------------------------------
# S6: lock file


@dataclass(frozen=True)
class Lock:
    present: bool
    entries: dict[str, str] = field(default_factory=dict)  # name -> sha256
    error: str | None = None


def lock_path(cfg: Any) -> Path:
    return Path(cfg.project_root) / LOCK_RELPATH


def read_lock(cfg: Any) -> Lock:
    path = lock_path(cfg)
    if not path.is_file():
        return Lock(False)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return Lock(True, {}, f"{LOCK_RELPATH.as_posix()} is unreadable: {exc}")
    entries = {}
    for name, entry in (data.get("skills") or {}).items():
        if isinstance(entry, dict) and isinstance(entry.get("sha256"), str):
            entries[str(name)] = entry["sha256"]
    return Lock(True, entries)


def write_lock(cfg: Any, skills: Sequence[Skill]) -> Path:
    """Pin every installed, not shadowed, not denied skill by content hash."""
    denied = set(settings_of(cfg).deny)
    lines = [
        "# Generated by `forge skills lock`: a skill whose SKILL.md changes after locking is excluded until re-locked.",
        "[skills]",
    ]
    for skill in sorted((s for s in skills if not s.shadowed_by and s.name not in denied), key=lambda s: s.name):
        lines.append(f'{json.dumps(skill.name)} = {{ source = {json.dumps(skill.source)}, sha256 = "{skill.sha256}" }}')
    path = lock_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return path


def lock_problem(settings: SkillsSettings, lock: Lock, name: str, sha256: str) -> str | None:
    """Why the lock excludes this skill content, or None."""
    if lock.error:
        return lock.error
    if lock.present and name in lock.entries and lock.entries[name] != sha256:
        return "changed since `forge skills lock` (sha256 differs from .forge/skills.lock)"
    if settings.lock and not lock.present:
        return "[skills] lock = true but .forge/skills.lock does not exist (run `forge skills lock`)"
    if settings.lock and name not in lock.entries:
        return "not in .forge/skills.lock ([skills] lock = true)"
    return None


# ---------------------------------------------------------------------------------------------------------------
# S2: deterministic ranking


def tokens(text: str) -> set[str]:
    """Lower-case alphanumeric words of length >= 3 minus the fixed stop words (design 8.4)."""
    return {w for w in _WORD.findall(text.lower()) if len(w) >= 3 and w not in STOP_WORDS}


@dataclass(frozen=True)
class Query:
    role: str
    trusted: str = ""
    request: str = ""
    risk: str | None = None
    surfaces: tuple[str, ...] = ()
    type: str | None = None
    size: str | None = None

    def map_keys(self) -> list[str]:
        keys = [f"role.{self.role}"]
        keys += [f"risk.{self.risk}"] if self.risk else []
        keys += [f"surface.{s}" for s in self.surfaces]
        keys += [f"type.{self.type}"] if self.type else []
        return keys


@dataclass(frozen=True)
class Scored:
    skill: Skill
    score: int
    reasons: tuple[str, ...]
    pinned: bool = False


@dataclass(frozen=True)
class Ranking:
    role: str
    limit: int
    min_score: int
    scored: tuple[Scored, ...]
    chosen: tuple[Scored, ...]
    excluded: tuple[tuple[str, str], ...] = ()
    rule: str = "deterministic"


def _idf(candidates: Sequence[Skill]) -> dict[str, int]:
    """Integer inverse document frequency: 1 + floor(log2(N / df)), so ties stay exact."""
    df: dict[str, int] = {}
    for skill in candidates:
        for token in _skill_tokens(skill)[3]:
            df[token] = df.get(token, 0) + 1
    total = len(candidates)
    return {token: 1 + int(math.floor(math.log2(total / count))) for token, count in df.items()}


def _skill_tokens(skill: Skill) -> tuple[set[str], set[str], set[str], set[str]]:
    name = tokens(skill.name.replace("-", " ").replace("_", " ").replace(".", " "))
    tags = tokens(" ".join(skill.tags))
    description = tokens(skill.description)
    return name, tags, description, name | tags | description


def _text_score(query: set[str], skill: Skill, idf: Mapping[str, int]) -> tuple[int, list[str]]:
    name, tags, description, _ = _skill_tokens(skill)
    total, reasons = 0, []
    for label, field_tokens, weight in (
        ("name", name, WEIGHT_NAME),
        ("tags", tags, WEIGHT_TAG),
        ("description", description, WEIGHT_DESCRIPTION),
    ):
        hits = sorted(query & field_tokens)
        if hits:
            points = weight * sum(idf.get(t, 1) for t in hits)
            total += points
            reasons.append(f"{label} {','.join(hits)} +{points}")
    return total, reasons


def rank(
    skills: Sequence[Skill],
    query: Query,
    settings: SkillsSettings,
    *,
    limit: int | None = None,
    lock: Lock | None = None,
) -> Ranking:
    """Score every eligible skill for the query (design 8.4) and keep the top `limit` with score >= min_score.

    Eligible: not shadowed, not denied, inside the role's `allow` list when one is set, and not excluded by the lock.
    Pins add 100, each `[skills.map]` hit 40, token overlap 8 (name) / 3 (tags) / 1 (description) per IDF unit;
    request-body tokens add at most 10 points in total. Order: score descending, then name.
    """
    limit = settings.max_per_role if limit is None else limit
    lock = lock or Lock(False)
    pins = settings.pin.get(query.role, ())
    allow = settings.allow.get(query.role)
    excluded: list[tuple[str, str]] = []
    candidates: list[Skill] = []
    for skill in skills:
        if skill.shadowed_by:
            continue
        if skill.name in settings.deny:
            excluded.append((skill.name, "denied by [skills.deny]"))
        elif allow is not None and skill.name not in allow:
            excluded.append((skill.name, f"not in [skills.allow] {query.role}"))
        elif problem := lock_problem(settings, lock, skill.name, skill.sha256):
            excluded.append((skill.name, problem))
        else:
            candidates.append(skill)
    names = {s.name for s in candidates}
    excluded += [(pin, "pinned but not installed or not eligible") for pin in pins if pin not in names]
    idf = _idf(candidates)
    trusted = tokens(query.trusted) | tokens(query.role.replace("-", " "))
    from_request = tokens(query.request[:REQUEST_CHARS]) - trusted
    scored: list[Scored] = []
    for skill in candidates:
        score, reasons = 0, []
        pinned = skill.name in pins
        if pinned:
            score += SCORE_PIN
            reasons.append(f"pinned for {query.role} +{SCORE_PIN}")
        for key in query.map_keys():
            if skill.name in settings.map.get(key, ()):
                score += SCORE_MAP
                reasons.append(f"map {key} +{SCORE_MAP}")
        points, why = _text_score(trusted, skill, idf)
        score += points
        reasons += why
        points, why = _text_score(from_request, skill, idf)
        if points:
            capped = min(points, REQUEST_CAP)
            score += capped
            note = f" (capped from {points})" if capped < points else ""
            reasons.append(f"request text [{'; '.join(why)}] +{capped}{note}")
        if score > 0:
            scored.append(Scored(skill, score, tuple(reasons), pinned))
    scored.sort(key=lambda s: (-s.score, s.skill.name))
    chosen = [s for s in scored if s.pinned or s.score >= settings.min_score][:limit]
    return Ranking(query.role, limit, settings.min_score, tuple(scored), tuple(chosen), tuple(excluded))


# ---------------------------------------------------------------------------------------------------------------
# S5: optional skill-ranker re-rank (only subsets and reorders the deterministic candidates)


def rerank_candidates(ranking: Ranking, settings: SkillsSettings) -> list[Scored]:
    """Candidates the skill-ranker may see: the top 2 x limit unpinned skills, and only when `rerank = true` and no
    unpinned skill reached `min_score` (the JEV `skills` decision falls back only when the rules cannot decide)."""
    if not settings.rerank or ranking.limit <= 0:
        return []
    if any(not s.pinned and s.score >= ranking.min_score for s in ranking.scored):
        return []
    return [s for s in ranking.scored if not s.pinned][: 2 * ranking.limit]


def candidate_lines(candidates: Sequence[Scored]) -> str:
    return "\n".join(f"{s.skill.name}: {s.skill.description or '(no description)'}" for s in candidates)


def picks_from(text: str) -> list[str] | None:
    match = re.match(r"^VERDICT: SKILLS picks=(\S+)", text.replace("\r\n", "\n").lstrip("\n"))
    if not match:
        return None
    return [] if match.group(1) == "none" else match.group(1).split(",")


def apply_rerank(ranking: Ranking, candidates: Sequence[Scored], picks: Sequence[str] | None) -> Ranking:
    """Pins first (always kept), then the agent's picks in its order; anything outside the candidates voids the
    answer and the deterministic choice stands."""
    allowed = {s.skill.name: s for s in candidates}
    if picks is None or any(p not in allowed for p in picks):
        return replace(ranking, rule="deterministic (skill-ranker answer invalid)")
    pinned = [s for s in ranking.chosen if s.pinned]
    picked = [
        replace(allowed[name], reasons=(*allowed[name].reasons, f"skill-ranker pick #{i}"))
        for i, name in enumerate(picks, 1)
    ]
    return replace(ranking, chosen=tuple([*pinned, *picked][: ranking.limit]), rule="skill-ranker re-rank")


# ---------------------------------------------------------------------------------------------------------------
# Selection for a role (S2 + S5 + S6), recorded as an artifact and an event (S4)


@dataclass(frozen=True)
class Chosen:
    """One selected skill with the exact text read for this step."""

    name: str
    source: str
    trust: str
    description: str
    sha256: str
    rank: int
    score: int
    body: str
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class Selection:
    role: str
    cycle: int
    ranking: Ranking
    chosen: tuple[Chosen, ...]
    dropped: tuple[tuple[str, str], ...] = ()


def _artifact_text(adir: Path, name: str) -> str:
    path = adir / name
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def ticket_query(cfg: Any, store: Any, ticket: Any, role: str, seat: str | None = None, extra: str = "") -> Query:
    """Query per (ticket, role, cycle): role, seat persona, title, risk and surfaces, type and size when routed,
    the triage summary and the plan's acceptance criteria; the request body separately (untrusted, capped)."""
    adir = Path(store.artifact_dir(ticket.id))
    triage = _artifact_text(adir, "triage.md").split("\n", 1)
    plan = _artifact_text(adir, "plan.md")
    criteria = [line for line in plan.splitlines() if re.match(r"^\s*(?:[-*]\s*)?\**AC\d+", line)]
    route = getattr(ticket, "route", None) or {}
    persona = re.sub(r"^(?:s[0-9]+-)?(?:r2-)?(?:advisory[1-9]-)?", "", seat or "")
    trusted = " ".join(
        part
        for part in (
            persona.replace("-", " "),
            extra,
            str(ticket.title or ""),
            triage[1] if len(triage) > 1 else "",
            "\n".join(criteria),
        )
        if part
    )
    try:
        request = store.get_body(ticket.id)
    except (KeyError, AttributeError):
        request = ""
    return Query(
        role=role,
        trusted=trusted,
        request=request or "",
        risk=getattr(ticket, "risk", None),
        surfaces=tuple(getattr(ticket, "surfaces", None) or ()),
        type=route.get("type") if isinstance(route, dict) else None,
        size=route.get("size") if isinstance(route, dict) else None,
    )


def _load(cfg: Any, ranking: Ranking, settings: SkillsSettings, lock: Lock) -> tuple[list[Chosen], list]:
    chosen, dropped = [], []
    for position, scored in enumerate(ranking.chosen, 1):
        skill = scored.skill
        root = source_root(cfg, skill.source)
        data, reason = read_skill(Path(skill.path), root) if root else (None, "its source is no longer configured")
        if data is None:
            dropped.append((skill.name, reason))
            continue
        digest = hashlib.sha256(data).hexdigest()
        problem = lock_problem(settings, lock, skill.name, digest)
        if problem:
            dropped.append((skill.name, problem))
            continue
        _, body = split_frontmatter(data.decode("utf-8"))
        chosen.append(
            Chosen(
                name=skill.name,
                source=skill.source,
                trust=skill.trust,
                description=skill.description,
                sha256=digest,
                rank=position,
                score=scored.score,
                body=body.strip(),
                reasons=scored.reasons,
            )
        )
    return chosen, dropped


def artifact_name(role: str, cycle: int, seat: str | None = None) -> str:
    return f"skills-{role}-{cycle}-{seat}.md" if seat else f"skills-{role}-{cycle}.md"


def render_artifact(selection: Selection) -> str:
    ranking = selection.ranking
    names = ",".join(c.name for c in selection.chosen) or "none"
    lines = [
        f"SKILLS: role={selection.role} cycle={selection.cycle} picks={names}",
        "",
        f"Written by the tool (not an agent). Rule: {ranking.rule}; keep at most {ranking.limit} with score >="
        f" {ranking.min_score} (pins always).",
        "",
        "## Chosen",
    ]
    for c in selection.chosen:
        lines.append(f"{c.rank}. {c.name} ({c.source}, {c.trust}) score={c.score} sha256={c.sha256[:12]}")
        lines += [f"   - {reason}" for reason in c.reasons]
    if not selection.chosen:
        lines.append("none")
    others = [s for s in ranking.scored if s.skill.name not in {c.name for c in selection.chosen}]
    if others:
        lines += ["", "## Other candidates"]
        lines += [f"- {s.skill.name} ({s.skill.source}) score={s.score}: {'; '.join(s.reasons)}" for s in others]
    if selection.dropped or ranking.excluded:
        lines += ["", "## Excluded"]
        lines += [f"- {name}: {reason}" for name, reason in (*selection.dropped, *ranking.excluded)]
    return "\n".join(lines)


def select(
    cfg: Any,
    store: Any,
    ticket: Any,
    role: str,
    cycle: int,
    *,
    seat: str | None = None,
    limit: int | None = None,
    rerank: Any = None,
    query_extra: str = "",
) -> Selection | None:
    """Rank and load the skills of one step, write `skills-<role>-<cycle>.md` and log `skills.selected`.

    `rerank(candidates) -> picks | None` runs the optional skill-ranker agent (S5); None when skill search is off.
    """
    settings = settings_of(cfg)
    if not settings.enabled or role == "skill-ranker":
        return None
    skills = ensure_index(cfg, store)
    lock = read_lock(cfg)
    query = ticket_query(cfg, store, ticket, role, seat, query_extra)
    ranking = rank(skills, query, settings, limit=limit, lock=lock)
    candidates = rerank_candidates(ranking, settings)
    if candidates and rerank is not None:
        ranking = apply_rerank(ranking, candidates, rerank(candidates))
    chosen, dropped = _load(cfg, ranking, settings, lock)
    selection = Selection(role, cycle, ranking, tuple(chosen), tuple(dropped))
    from agent_factory.agent import write_artifact

    name = artifact_name(role, cycle, seat)
    write_artifact(store, ticket.id, name, render_artifact(selection))
    store.event(
        ticket.id,
        "skills.selected",
        {
            "role": role,
            "cycle": cycle,
            "artifact": name,
            "rule": ranking.rule,
            "skills": [{"name": c.name, "source": c.source, "score": c.score, "sha256": c.sha256} for c in chosen],
            "excluded": [list(pair) for pair in (*dropped, *ranking.excluded)],
        },
    )
    return selection


def selection_from_records(cfg: Any, role: str, cycle: int, records: Sequence[Any]) -> Selection | None:
    """A selection made by the caller (`run_role(skills=[...])`, e.g. a connector's `SkillRecord`s or a council
    seat's persona skills): delivered as given, in order, with their trust; an empty sequence means no skills."""
    if not records:
        return None
    unique: dict[str, Any] = {}
    for record in records:
        unique.setdefault(record.name, record)  # the first record of each name wins
    chosen = tuple(
        Chosen(
            name=r.name,
            source=r.source,
            trust=r.trust,
            description=r.description,
            sha256=r.sha256,
            rank=position,
            score=0,
            body=(r.body or "").strip(),
            reasons=("given by the caller",),
        )
        for position, r in enumerate(unique.values(), 1)
    )
    settings = settings_of(cfg)
    ranking = Ranking(role, len(chosen), settings.min_score, (), (), rule="given by the caller")
    return Selection(role, cycle, ranking, chosen)


# ---------------------------------------------------------------------------------------------------------------
# S3: delivery per runtime


@dataclass(frozen=True)
class Delivered:
    name: str
    source: str
    trust: str
    sha256: str
    rank: int
    score: int
    delivery: str  # prompt | data | native
    body: str = ""
    truncated: bool = False


@dataclass(frozen=True)
class DeliveryPlan:
    skills: tuple[Delivered, ...] = ()
    omitted: tuple[tuple[str, str], ...] = ()

    @property
    def native(self) -> tuple[str, ...]:
        return tuple(d.name for d in self.skills if d.delivery == DELIVERY_NATIVE)

    def rows(self) -> list[dict[str, Any]]:
        return [
            {"name": d.name, "source": d.source, "sha256": d.sha256, "delivery": d.delivery, "rank": d.rank,
             "score": d.score}
            for d in self.skills
        ]  # fmt: skip


def native_hermes(cfg: Any, runtime: str, profile: str | None) -> bool:
    """Hermes `--skills` only when `[runtimes.<name>] native_skills = true` on a Hermes adapter and no profile: the
    `hermes` source indexes the default Hermes home, and an unknown name makes Hermes exit 1 (`unknown_skill`)."""
    overrides = (getattr(cfg, "runtimes", None) or {}).get(runtime) or {}
    configured = settings_of(cfg).source.get("hermes")
    default_home = configured is None or not configured.path
    # a runtime env that points Hermes at another home would not know the indexed names (exit 1, unknown_skill)
    same_home = (overrides.get("env") or {}).get("HERMES_HOME") in (None, str(hermes_home()))
    enabled = bool(overrides.get("native_skills"))
    return enabled and runtime_identity(cfg, runtime) == "hermes" and not profile and default_home and same_home


def plan_delivery(cfg: Any, selection: Selection | None, runtime: str, profile: str | None = None) -> DeliveryPlan:
    """How this attempt receives the selected skills: natively (Hermes skills, opt-in) or in the prompt, each body cut
    to `max_chars_per_skill` and all prompt bodies together to `max_chars`; what does not fit is omitted."""
    if selection is None or not selection.chosen:
        return DeliveryPlan()
    settings = settings_of(cfg)
    native = native_hermes(cfg, runtime, profile)
    budget = settings.max_chars
    out: list[Delivered] = []
    omitted: list[tuple[str, str]] = []
    for c in selection.chosen:
        common = {"name": c.name, "source": c.source, "trust": c.trust, "sha256": c.sha256, "rank": c.rank,
                  "score": c.score}  # fmt: skip
        if native and c.source == "hermes" and c.trust == "instructions":
            # a reference skill stays fenced data in the prompt: preloading it would make it an instruction
            out.append(Delivered(**common, delivery=DELIVERY_NATIVE))
            continue
        if budget <= 0:
            omitted.append((c.name, f"[skills] max_chars = {settings.max_chars} reached"))
            continue
        cap = min(settings.max_chars_per_skill, budget)
        body = c.body[:cap]
        budget -= len(body)
        delivery = DELIVERY_PROMPT if c.trust == "instructions" else DELIVERY_DATA
        out.append(Delivered(**common, delivery=delivery, body=body, truncated=len(c.body) > cap))
    return DeliveryPlan(tuple(out), tuple(omitted))


def skills_file_text(plan: DeliveryPlan) -> str:
    """The `{skills_file}` content for a command runtime: the prompt's skills, rendered the same way (reference
    skills fenced as data with their own nonce), so the file is no second, unfenced channel."""
    lines = skills_section([d for d in plan.skills if d.delivery != DELIVERY_NATIVE], secrets.token_hex(6))
    return "\n".join(lines).strip() + "\n"


# ---------------------------------------------------------------------------------------------------------------
# CLI: forge skills index | search | show | lock


def _open(args: argparse.Namespace) -> tuple[Any, Any]:
    from agent_factory.cli import open_store
    from agent_factory.config import load_config

    root = Path(getattr(args, "project_root", None) or Path.cwd())
    return load_config(root), open_store(root)


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, default=str))


def cmd_skills(args: argparse.Namespace) -> int:
    cfg, store = _open(args)
    settings = settings_of(cfg)
    with store:
        if args.skills_command == "index":
            result = scan(cfg)
            skills = ensure_index(cfg, store, rescan=True)
            if args.json:
                _print_json({"skills": [s.row() | {"trust": s.trust} for s in skills], "warnings": result.warnings})
                return 0
            by_source: dict[str, int] = {}
            for skill in skills:
                by_source[skill.source] = by_source.get(skill.source, 0) + 1
            for source, root in result.roots:
                print(f"{source:<16} {by_source.get(source, 0):>4} skill(s)  {root or '(connector)'}")
            shadowed = sum(1 for s in skills if s.shadowed_by)
            print(f"indexed {len(skills)} skill(s), {shadowed} shadowed by an earlier source")
            for warning in result.warnings:
                print(f"WARN {warning}")
            return 0
        if args.skills_command == "search":
            skills = ensure_index(cfg, store)
            query = Query(role=args.role or "", trusted=args.text)
            if args.ticket:
                ticket = store.get(args.ticket)
                base = ticket_query(cfg, store, ticket, args.role or "implementer")
                query = replace(base, trusted=f"{base.trusted} {args.text}")
            ranking = rank(skills, query, settings, lock=read_lock(cfg))
            chosen = {s.skill.name for s in ranking.chosen}
            if args.json:
                _print_json(
                    {
                        "role": query.role,
                        "chosen": [s.skill.name for s in ranking.chosen],
                        "scored": [
                            {
                                "name": s.skill.name,
                                "source": s.skill.source,
                                "score": s.score,
                                "reasons": list(s.reasons),
                            }
                            for s in ranking.scored
                        ],  # fmt: skip
                        "excluded": [list(pair) for pair in ranking.excluded],
                    }
                )
                return 0
            if not ranking.scored:
                print("no skill matches")
            for position, s in enumerate(ranking.scored, 1):
                mark = "*" if s.skill.name in chosen else " "
                print(f"{mark}{position:>3}. {s.skill.name} ({s.skill.source}, {s.skill.trust}) score={s.score}")
                for reason in s.reasons:
                    print(f"        {reason}")
            for name, reason in ranking.excluded:
                print(f"  excluded {name}: {reason}")
            print(f"* = selected (top {ranking.limit} with score >= {ranking.min_score}; pins always)")
            return 0
        if args.skills_command == "show":
            ticket = store.get(args.ticket)
            rows = store.attempt_skills(ticket.id)
            if args.json:
                _print_json(rows)
                return 0
            if not rows:
                print(f"{ticket.id}: no attempt received skills")
            attempt = None
            for row in rows:
                if row["attempt_id"] != attempt:
                    attempt = row["attempt_id"]
                    print(f"attempt #{attempt} {row['role']} via {row['runtime']} -> {row['outcome'] or 'running'}")
                print(
                    f"  {row['rank']}. {row['name']} ({row['source']}) {row['delivery']} score={row['score']}"
                    f" sha256={row['sha256'][:12]}"
                )
            return 0
        skills = ensure_index(cfg, store, rescan=True)
        path = write_lock(cfg, skills)
        print(f"locked {len(read_lock(cfg).entries)} skill(s) in {path}")
        return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser("skills", help="skill search: index, search with reasons, per-ticket record, lock")
    sub = parser.add_subparsers(dest="skills_command", required=True)
    index = sub.add_parser("index", help="re-scan every configured skill source")
    index.add_argument("--json", action="store_true")
    search = sub.add_parser("search", help="rank skills for a text (and optionally a role and ticket), with reasons")
    search.add_argument("text")
    search.add_argument("--role", default=None)
    search.add_argument("--ticket", default=None)
    search.add_argument("--json", action="store_true")
    show = sub.add_parser("show", help="the skills each attempt of a ticket received")
    show.add_argument("ticket")
    show.add_argument("--json", action="store_true")
    sub.add_parser("lock", help="pin every installed skill by hash in .forge/skills.lock")
    parser.set_defaults(func=cmd_skills)

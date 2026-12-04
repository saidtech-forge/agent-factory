# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ASSETS = REPO_ROOT / "src" / "agent_factory" / "ops_assets"
SKILL = REPO_ROOT / "integrations" / "hermes" / "agent-factory" / "SKILL.md"
COPYRIGHT = "Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved."
OPS_SOURCES = [
    *(REPO_ROOT / "src" / "agent_factory" / f"{name}.py" for name in ("opsutil", "init", "doctor", "sources", "board")),
    *(REPO_ROOT / "tests" / "ops").glob("*.py"),
]


def frontmatter(text: str) -> dict[str, str]:
    assert text.startswith("---\n"), "frontmatter must start at byte 0"
    block = text[4 : text.index("\n---\n", 4)]
    return {k.strip(): v.strip() for k, v in (line.split(":", 1) for line in block.splitlines() if ":" in line)}


def test_hermes_skill_frontmatter() -> None:
    text = SKILL.read_text(encoding="utf-8")
    meta = frontmatter(text)
    assert meta["name"] == "agent-factory"
    description = meta["description"].strip('"')
    assert len(description) <= 60 and description.startswith("Use when ") and description.endswith(".")
    assert re.fullmatch(r"Use when [^.]+\. [^.]+\.", description), "description must read 'Use when X. Y.'"
    assert re.fullmatch(r"\d+\.\d+\.\d+", meta["version"])
    assert meta["author"].startswith("Mahmoud Said Hassan")
    assert meta["license"] == "Proprietary"
    assert meta["platforms"] == "[linux, macos, windows]"
    assert "hermes:" in text and re.search(r"^\s+tags: \[.+\]$", text, re.M)


@pytest.mark.parametrize(
    "needle",
    [
        "uv tool install",
        "forge init",
        "forge doctor",
        "forge run",
        "background=true",
        'runtime = "hermes"',
        "profile =",
        "forge status",
        "forge board",
        "needs-owner",
        "forge answer",
        "## Pitfalls",
    ],
)
def test_hermes_skill_covers_workflow(needle: str) -> None:
    assert needle in SKILL.read_text(encoding="utf-8")


def test_hermes_skill_has_no_machine_local_paths() -> None:
    text = SKILL.read_text(encoding="utf-8")
    assert not re.search(r"(?<![A-Za-z])[A-Za-z]:[\\/]|/home/|/Users/", text)


@pytest.mark.parametrize(("integration", "asset"), [("claude", "claude_forge.md"), ("opencode", "opencode_forge.md")])
def test_integration_wrappers_match_packaged_copies(integration: str, asset: str) -> None:
    repo_copy = (REPO_ROOT / "integrations" / integration / "forge.md").read_bytes()
    assert repo_copy == (ASSETS / asset).read_bytes()
    assert b"\r" not in repo_copy


@pytest.mark.parametrize("path", OPS_SOURCES, ids=lambda p: p.name)
def test_ops_sources_carry_copyright(path: Path) -> None:
    assert path.read_text(encoding="utf-8").splitlines()[0] == f"# {COPYRIGHT}"


@pytest.mark.parametrize("path", [*sorted(ASSETS.iterdir()), SKILL], ids=lambda p: p.name)
def test_assets_carry_copyright(path: Path) -> None:
    assert COPYRIGHT in path.read_text(encoding="utf-8")

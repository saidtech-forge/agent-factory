# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.
"""Tests for scripts/render_factory_diagram.py: status rules, validation, mermaid overlays, determinism, --check."""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "render_factory_diagram.py"
STATUS = "docs/assets/factory-status.toml"
PLAN = "plans/council-skills-groups-jev-plan.md"


def _load():
    spec = importlib.util.spec_from_file_location("render_factory_diagram", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


rfd = _load()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A tree with the real status file and plan but none of the source files, and no marked markdown."""
    for rel in (STATUS, PLAN):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / rel, tmp_path / rel)
    _strip_mermaid_tables(tmp_path)
    _pin_open_prs(tmp_path)
    _reset_done_tasks(tmp_path, "C")
    return tmp_path


# The live status file changes as parts land; the tests pin the parts they reason about to an open PR.
PINNED_PRS = {"D-runtimes": 5, "E-runner": 5, "F-sandbox": 5, "I": 5}


def _pin_open_prs(root: Path) -> None:
    text = (root / STATUS).read_text(encoding="utf-8")
    blocks = text.split("[[part]]\n")
    for index, block in enumerate(blocks):
        part = re.match(r'id = "([^"]+)"', block)
        if part and part.group(1) in PINNED_PRS:
            block = re.sub(r"^pr = \d+\n", "", block, flags=re.M)
            body, sep, tail = block.partition("\n\n")
            blocks[index] = f"{body}\npr = {PINNED_PRS[part.group(1)]}{sep}{tail}"
    (root / STATUS).write_text("[[part]]\n".join(blocks), encoding="utf-8", newline="\n")


def _reset_done_tasks(root: Path, part_id: str) -> None:
    """The tests reason about part C from scratch; its live `done_tasks` grow as the JEV tasks land."""
    text = (root / STATUS).read_text(encoding="utf-8")
    blocks = text.split("[[part]]\n")
    for index, block in enumerate(blocks):
        if re.match(rf'id = "{re.escape(part_id)}"\n', block):
            blocks[index] = re.sub(r"^done_tasks = \[.*\]$", "done_tasks = []", block, flags=re.M)
    (root / STATUS).write_text("[[part]]\n".join(blocks), encoding="utf-8", newline="\n")


def _strip_mermaid_tables(root: Path) -> None:
    text = (root / STATUS).read_text(encoding="utf-8")
    text = re.sub(r"^\[mermaid\.[^\]]+\]\n(?:[^\[\n].*\n|\n)*", "", text, flags=re.M)
    (root / STATUS).write_text(text, encoding="utf-8", newline="\n")


def _touch(root: Path, *rels: str) -> None:
    for rel in rels:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("x\n", encoding="utf-8")


def _edit_status(root: Path, old: str, new: str) -> None:
    text = (root / STATUS).read_text(encoding="utf-8")
    assert old in text, old
    (root / STATUS).write_text(text.replace(old, new, 1), encoding="utf-8", newline="\n")


def _status(root: Path, part: str) -> str:
    return rfd.load(root).part_status[part].badge()


def _paths(root: Path, part: str) -> tuple[str, ...]:
    return rfd.load(root).part_by_id[part].paths


# ---------------------------------------------------------------- status rules


def test_part_with_all_paths_is_available(root: Path) -> None:
    assert _status(root, "B") == "designed"
    _touch(root, *_paths(root, "B"))
    assert _status(root, "B") == "available"


def test_missing_paths_with_pr_show_in_pr(root: Path) -> None:
    assert _status(root, "I") == "in PR #5"
    _touch(root, *_paths(root, "I"))
    assert _status(root, "I") == "available"


def test_missing_paths_without_pr_are_designed_with_task_progress(root: Path) -> None:
    assert _status(root, "C") == "designed · 0/12 tasks"


def test_partial_build_is_in_progress_until_every_task_is_done(root: Path) -> None:
    paths = _paths(root, "C")
    _touch(root, paths[0])
    assert _status(root, "C") == "in progress · 0/12 tasks"
    _touch(root, *paths)
    all_j = ", ".join(f'"J{n}"' for n in range(1, 13))
    _edit_status(root, f"plan_tasks = [{all_j}]\ndone_tasks = []", f'plan_tasks = [{all_j}]\ndone_tasks = ["J1", "J2"]')
    assert _status(root, "C") == "in progress · 2/12 tasks"
    _edit_status(root, 'done_tasks = ["J1", "J2"]', f"done_tasks = [{all_j}]")
    assert _status(root, "C") == "available · 12/12 tasks"


def test_task_bindings_follow_done_tasks(root: Path) -> None:
    model = rfd.load(root)
    assert model.resolve("P4.3").badge() == "available · task P4.3"
    assert model.resolve("P4.5").badge() == "available · task P4.5"
    assert model.resolve("M1").badge() == "available · task M1"
    assert model.resolve("J1").badge() == "designed · task J1"  # the fixture resets part C's done_tasks
    assert model.resolve(["E-state", "I"]).key == "pr"


# ---------------------------------------------------------------- validation


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('plan_tasks = ["J1",', 'plan_tasks = ["J99", "J1",', "plan task J99 is not in"),
        ('"J12"]\ndone_tasks = []', '"J12"]\ndone_tasks = ["G1"]', "done_tasks G1 are not in its plan_tasks"),
        (
            'plan_tasks = ["G1", "G2",',
            'plan_tasks = ["J1", "G1", "G2",',
            "plan task J1 is listed by both C and D-groups",
        ),
        (
            'plan_tasks = ["M1", "M2", "M3", "M4", "M5", "M6"]',
            'plan_tasks = ["M1", "M2", "M3", "M4", "M5"]',
            "plan tasks not assigned to any part: M6",
        ),
        ('short = "intake"', 'short = "intake"\nowner = "me"', "unknown key `owner`"),
        ('paths = ["src/agent_factory/sources.py"]', 'paths = ["../outside.py"]', "must be relative"),
        ('pr = 5\n\n[[part]]\nid = "D-groups"', 'pr = 0\n\n[[part]]\nid = "D-groups"', "positive PR number"),
        ('E = ["E-state", "E-runner"]', 'E = ["E-state", "E-runner"]\nZ = "A"', "Z is not a slot"),
        ('council = "E-council"', 'council = "nope"', "'nope' is neither a part id nor a plan task id"),
    ],
)
def test_invalid_status_file_is_rejected(root: Path, old: str, new: str, message: str) -> None:
    _edit_status(root, old, new)
    with pytest.raises(rfd.StatusError, match=re.escape(message)):
        rfd.load(root)


def test_missing_plan_file_is_reported(root: Path) -> None:
    (root / PLAN).unlink()
    with pytest.raises(rfd.StatusError, match="plan file .* does not exist"):
        rfd.load(root)


def test_invalid_file_exits_2_with_the_reason(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _edit_status(root, 'plan_tasks = ["J1",', 'plan_tasks = ["J99", "J1",')
    assert rfd.main(["--root", str(root)]) == 2
    assert "J99" in capsys.readouterr().err


# ---------------------------------------------------------------- SVG output


def test_svgs_are_self_contained_and_status_driven(root: Path) -> None:
    outputs = rfd.render_all(root)
    assert set(outputs) == {
        "docs/assets/agent-factory-a-to-z.svg",
        "docs/assets/agent-factory-overview.svg",
        "docs/assets/council-personas.svg",
    }
    for content in outputs.values():
        assert content.startswith("<!-- Copyright (c) 2026 Mahmoud Said Hassan.")
        assert "var(" not in content
        assert "@import" not in content and 'href="http' not in content
        assert re.search(r'<rect x="0" y="0" width="\d+" height="\d+" fill="#ffffff"/>', content)
    a_to_z = outputs["docs/assets/agent-factory-a-to-z.svg"]
    assert ">in PR #5<" in a_to_z
    assert ">designed · 0/12 tasks<" in a_to_z
    done = sum(len(part.get("done_tasks", [])) for part in tomllib.loads((root / STATUS).read_text("utf-8"))["part"])
    assert f"Plan: {done}/45 tasks done" in a_to_z
    before = a_to_z.count(">in PR #5<")
    _touch(root, *_paths(root, "I"))  # the orchestrator lands: its badge flips, the other PR #5 parts stay
    after = rfd.render_all(root)["docs/assets/agent-factory-a-to-z.svg"]
    assert after.count(">in PR #5<") == before - 1
    assert "merge PR #5 (runtimes, runner, sandbox)" in after


def test_rendering_is_deterministic(root: Path) -> None:
    assert rfd.render_all(root) == rfd.render_all(root)
    assert rfd.main(["--root", str(root)]) == 0
    first = {p: (root / p).read_bytes() for p in rfd.render_all(root)}
    assert rfd.main(["--root", str(root)]) == 0
    assert first == {p: (root / p).read_bytes() for p in first}


# ---------------------------------------------------------------- mermaid overlays

FLOW = """# Title

Prose before stays as it is.

<!-- factory-diagram:demo-flow:start -->
```mermaid
flowchart LR
    T[triage] --> L[land]
    L --> P0_1[interfaces]
```
<!-- factory-diagram:demo-flow:end -->

Prose after stays as it is.

<!-- factory-diagram:demo-state:start -->
```mermaid
stateDiagram-v2
    state "needs-owner" as needs_owner
    triage --> needs_owner: ESCALATE
```
<!-- factory-diagram:demo-state:end -->

<!-- factory-diagram:demo-seq:start -->
```mermaid
sequenceDiagram
    participant O as orchestrator
    participant S as state
    O->>S: move
```
<!-- factory-diagram:demo-seq:end -->
"""

BINDINGS = """
[mermaid.demo-flow.bind]
T = "E-runner"
L = "G"

[mermaid.demo-state.bind]
triage = "C"
needs_owner = "E-state"

[mermaid.demo-seq.bind]
O = "I"
S = "E-state"
"""


@pytest.fixture
def marked(root: Path) -> Path:
    (root / "README.md").write_text(FLOW, encoding="utf-8", newline="\n")
    with (root / STATUS).open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(BINDINGS)
    _touch(root, *_paths(root, "G"), *_paths(root, "E-state"))
    return root


def test_mermaid_blocks_get_status_classes_and_a_legend(marked: Path) -> None:
    text = rfd.render_all(marked)["README.md"]
    assert text.startswith("# Title\n\nProse before stays as it is.\n")
    assert "Prose after stays as it is." in text
    assert "    class L,P0_1 available\n" in text  # P0_1 auto-binds to plan task P0.1, done in phase 0
    assert "    class T inpr\n" in text
    assert "    class needs_owner available\n    class triage designed\n" in text
    assert "    participant O as orchestrator (in PR #5)\n" in text
    assert "    participant S as state (available)\n" in text
    assert text.count("Live status from [factory-status.toml](docs/assets/factory-status.toml)") == 3


def test_mermaid_overlay_is_idempotent(marked: Path) -> None:
    assert rfd.main(["--root", str(marked)]) == 0
    once = (marked / "README.md").read_bytes()
    assert rfd.main(["--root", str(marked)]) == 0
    assert (marked / "README.md").read_bytes() == once
    assert once.count(b"factory-status:start") == 2
    assert once.count(b"(in PR #5)") == 1


def test_mermaid_binding_to_a_missing_node_fails(marked: Path) -> None:
    _edit_status(marked, 'L = "G"', 'L = "G"\nGONE = "G"')
    with pytest.raises(rfd.StatusError, match="bound node GONE does not appear"):
        rfd.render_all(marked)


def test_mermaid_table_without_markers_fails(root: Path) -> None:
    with (root / STATUS).open("a", encoding="utf-8", newline="\n") as handle:
        handle.write('\n[mermaid.orphan.bind]\nX = "A"\n')
    with pytest.raises(rfd.StatusError, match="no factory-diagram:orphan markers"):
        rfd.render_all(root)


# ---------------------------------------------------------------- --check


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def test_check_passes_on_fresh_output_and_fails_when_a_part_lands(marked: Path) -> None:
    assert _run(marked, "--check").returncode == 1  # nothing rendered yet
    assert _run(marked).returncode == 0
    ok = _run(marked, "--check")
    assert ok.returncode == 0, ok.stderr
    assert "up to date" in ok.stdout

    _touch(marked, *_paths(marked, "I"))  # the orchestrator lands without re-rendering
    stale = _run(marked, "--check")
    assert stale.returncode == 1
    assert "out of date" in stale.stderr
    assert "docs/assets/agent-factory-a-to-z.svg" in stale.stderr
    assert "README.md" in stale.stderr
    assert "python scripts/render_factory_diagram.py" in stale.stderr


def test_check_ignores_crlf_checkouts(marked: Path) -> None:
    assert _run(marked).returncode == 0
    svg = marked / "docs/assets/agent-factory-a-to-z.svg"
    svg.write_bytes(svg.read_bytes().replace(b"\n", b"\r\n"))
    assert _run(marked, "--check").returncode == 0


def test_repository_diagrams_are_up_to_date() -> None:
    result = _run(REPO, "--check")
    assert result.returncode == 0, result.stderr

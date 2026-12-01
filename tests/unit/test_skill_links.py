"""The step skills of the gate script: each Claude Code skill file is a link to the one copy.

The step is run on a copy of `scripts/check.sh` over copies of `.agents/skills/` and
`.claude/skills/` in a throwaway tree, links kept as links.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    (tmp_path / "scripts").mkdir()
    shutil.copy2(REPO / "scripts" / "check.sh", tmp_path / "scripts" / "check.sh")
    for folder in (".agents/skills", ".claude/skills"):
        shutil.copytree(REPO / folder, tmp_path / folder, symlinks=True)
    return tmp_path


def run_skills(tree: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "scripts/check.sh", "skills"],
        cwd=tree,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_the_links_to_the_one_copy_pass(tree: Path) -> None:
    result = run_skills(tree)
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_regular_file_with_the_same_bytes_fails_and_names_the_skill(tree: Path) -> None:
    claude = tree / ".claude/skills/ship/SKILL.md"
    claude.unlink()
    shutil.copyfile(tree / ".agents/skills/ship/SKILL.md", claude)
    result = run_skills(tree)
    assert result.returncode != 0
    assert "ship" in result.stderr


@pytest.mark.parametrize(
    "target",
    [
        "../../../.agents/skills/evaluate/SKILL.md",  # another skill's file
        "../../../.agents/skills/backlog/SKILL.md\n",  # the path plus a trailing newline
    ],
)
def test_a_link_with_another_target_fails_and_names_the_skill(tree: Path, target: str) -> None:
    claude = tree / ".claude/skills/backlog/SKILL.md"
    claude.unlink()
    claude.symlink_to(target)
    result = run_skills(tree)
    assert result.returncode != 0
    assert "backlog" in result.stderr

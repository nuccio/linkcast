"""The cost per article is written in one place, docs/core-workflow.md; the other documents link to it."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OLD_ESTIMATES = ("0.45 USD", "68 USD")


def test_old_cost_estimates_are_written_nowhere():
    files = subprocess.run(
        ["git", "ls-files", "*.md"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    found = [
        f"{name}: {figure}"
        for name in files
        if (ROOT / name).is_file()
        for figure in OLD_ESTIMATES
        if figure in (ROOT / name).read_text(encoding="utf-8")
    ]
    assert found == []

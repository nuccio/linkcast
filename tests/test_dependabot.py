"""Dependabot covers the GitHub Actions and the Python dependencies of ``uv.lock`` (#316).

The check reads the text, so it needs no YAML library.
"""

import re
from pathlib import Path

import pytest

CONFIG = Path(__file__).resolve().parents[1] / ".github" / "dependabot.yml"
ECOSYSTEMS = ["github-actions", "uv"]


def entries() -> dict[str, str]:
    """Return the text of each entry of ``updates``, by package ecosystem."""
    text = CONFIG.read_text(encoding="utf-8")
    parts = re.split(r"^  - package-ecosystem: (\S+)\n", text, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2]))


def test_the_ecosystems():
    assert sorted(entries()) == ECOSYSTEMS


@pytest.mark.parametrize("ecosystem", ECOSYSTEMS)
def test_weekly_with_a_7_day_cooldown_and_one_group(ecosystem):
    entry = entries()[ecosystem]
    assert "    directory: /\n" in entry
    assert "    schedule:\n      interval: weekly\n" in entry
    assert "    cooldown:\n      default-days: 7\n" in entry
    assert f'    groups:\n      {ecosystem}:\n        patterns: ["*"]\n' in entry

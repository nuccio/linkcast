"""Dependabot covers the GitHub Actions, the Python dependencies of ``uv.lock`` (#316)
and the base image of the Dockerfiles (#341).

The check reads the text, so it needs no YAML library.
"""

import re
import subprocess
from pathlib import Path

import pytest

CONFIG = Path(__file__).resolve().parents[1] / ".github" / "dependabot.yml"
ECOSYSTEMS = ["docker", "github-actions", "uv"]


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
    if ecosystem != "docker":
        assert "    directory: /\n" in entry
    assert "    schedule:\n      interval: weekly\n" in entry
    assert "    cooldown:\n      default-days: 7\n" in entry
    assert f'    groups:\n      {ecosystem}:\n        patterns: ["*"]\n' in entry


def dockerfiles() -> list[Path]:
    root = CONFIG.parents[1]
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "*Dockerfile"],
        cwd=root, capture_output=True, text=True, check=True,
    ).stdout.split()
    return [root / name for name in listed]


def test_every_dockerfile_starts_from_the_same_pinned_base():
    lines = set()
    for path in dockerfiles():
        found = re.findall(r"^FROM .*$", path.read_text(encoding="utf-8"), flags=re.MULTILINE)
        assert len(found) == 1, path
        lines.add(found[0])
    assert len(lines) == 1, lines
    assert re.fullmatch(r"FROM python:3\.13\.\d+-slim-trixie@sha256:[0-9a-f]{64}", lines.pop())


def test_docker_covers_every_dockerfile_and_only_patches_of_python():
    entry = entries()["docker"]
    root = CONFIG.parents[1]
    folders = {"/" + path.parent.relative_to(root).as_posix().lstrip(".") for path in dockerfiles()}
    assert set(re.findall(r"^      - (/\S*)$", entry, flags=re.MULTILINE)) == folders
    assert (
        "      - dependency-name: python\n        update-types:\n"
        "          - version-update:semver-minor\n          - version-update:semver-major\n"
    ) in entry

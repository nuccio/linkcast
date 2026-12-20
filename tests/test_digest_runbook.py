"""Checks on the runbook of the digest sender (``infra/digest-sender.md``).

The runbook is run by hand by the maintainer. These checks keep its links
working, the settings it relies on in place, and the repository free of
identifiers: no project id, service address or secret.
"""

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = REPO_ROOT / "infra" / "digest-sender.md"
SETTINGS = REPO_ROOT / ".claude" / "settings.json"

STEPS = [
    "Preconditions",
    "Secret file",
    "Entry address file",
    "Check",
    "Test call",
    "Scheduled task",
    "Accepted risk",
    "Rotation",
    "Removal",
]


def text() -> str:
    return RUNBOOK.read_text(encoding="utf-8")


def headings(markdown: str) -> list[str]:
    found = []
    in_fence = False
    for line in markdown.splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        match = re.match(r"#{1,6} (.+)", line)
        if match and not in_fence:
            found.append(match.group(1))
    return found


def test_settings_still_deny_reading_the_config_folder():
    settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
    assert "Read(~/.config/linkcast/**)" in settings["permissions"]["deny"]
    assert "Read(~/.config/linkcast/**)" in text()


def test_runbook_holds_no_identifier_or_secret():
    body = text()
    assert not re.search(r"https?://[^\s)`\"]*\.run\.app", body)
    assert not re.search(r"https?://[^\s)`\"]*cloudfunctions\.net", body)
    assert not re.search(r"projects/[a-z][a-z0-9-]{4,}", body)
    assert not re.search(r"\b[a-z][a-z0-9-]{4,28}[a-z0-9]\.iam\.gserviceaccount\.com", body)
    assert not re.search(r"[A-Za-z0-9_\-]{32,}", body)  # no long token-like value


def test_internal_links_are_valid():
    body = text()
    anchors = {
        re.sub(r"[^\w\- ]", "", h.strip().lower()).replace(" ", "-")
        for h in headings(body)
    }
    for target in re.findall(r"\]\(([^)\s]+)\)", body):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        file_part, _, anchor = target.partition("#")
        if file_part:
            assert (RUNBOOK.parent / file_part).resolve().exists(), target
        elif anchor:
            assert anchor in anchors, target

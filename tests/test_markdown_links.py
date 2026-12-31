"""The internal links and anchors of every tracked Markdown file resolve."""

import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
FILES = subprocess.run(
    ["git", "ls-files", "-z", "*.md"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
).stdout.split("\0")[:-1]


def prose(markdown: str) -> list[str]:
    """The lines outside the code blocks. A fence may be indented, in a list."""
    lines, fence = [], ""
    for line in markdown.splitlines():
        mark = re.match(r"\s*(`{3,}|~{3,})", line)
        if fence:
            if mark and mark[1].startswith(fence) and line.strip() == mark[1]:
                fence = ""
        elif mark:
            fence = mark[1]
        else:
            lines.append(line)
    assert not fence, "a code block is not closed"
    return lines


def github_anchor(heading: str) -> str:
    """The anchor GitHub generates for a Markdown heading."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)  # a link counts as its text
    return re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")


def anchors(markdown: str) -> set[str]:
    found: set[str] = set()
    seen: dict[str, int] = {}
    for line in prose(markdown):
        if heading := re.match(r"#{1,6} (.+)", line):
            anchor = github_anchor(heading[1])
            number = seen.get(anchor, 0)
            seen[anchor] = number + 1
            found.add(f"{anchor}-{number}" if number else anchor)
    return found


def links(markdown: str) -> list[str]:
    """The targets of the links, not those written as inline code."""
    body = "\n".join(re.sub(r"(`+).+?\1", "", line) for line in prose(markdown))
    return re.findall(r"\]\(([^)\s]+)\)", body)


def test_github_anchor_matches_github_rules():
    assert github_anchor("Waiting for CI") == "waiting-for-ci"
    assert github_anchor("Approvals, merges and stops") == "approvals-merges-and-stops"
    assert github_anchor("The owner's own set-up") == "the-owners-own-set-up"


@pytest.mark.parametrize("name", FILES)
def test_the_internal_links_resolve(name):
    path = REPO_ROOT / name
    for target in links(path.read_text(encoding="utf-8")):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        file_part, _, anchor = target.partition("#")
        linked = (path.parent / file_part).resolve() if file_part else path
        assert linked.exists(), target
        if anchor and linked.suffix == ".md":
            assert anchor in anchors(linked.read_text(encoding="utf-8")), target

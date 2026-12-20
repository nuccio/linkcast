"""Checks on the runbook of the digest reader (``infra/digest-reader.md``, #151).

The runbook is run by hand by the maintainer. These checks keep its links
working and the repository free of identifiers.
"""

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = REPO_ROOT / "infra" / "digest-reader.md"

sys.path.insert(0, str(REPO_ROOT / "tests"))
import test_infra_runbook as runbook  # noqa: E402

STEPS = [
    "Preconditions",
    "Notion integration",
    "Service account and roles",
    "Deploy",
    "Test run",
    "Manual resend",
    "Rotation",
    "Removal",
]


def text() -> str:
    return RUNBOOK.read_text(encoding="utf-8")


def test_runbook_has_no_identifiers_and_known_variables_only():
    body = text()
    assert runbook.identifier_problems(body) == []
    assert not re.search(r"[0-9a-f]{32}", body)
    allowed = {"PROJECT_ID", "REGION", "NOTION_TOKEN_VALUE", "NOTION_TOKEN_SECRET", "DIGEST_SA"}
    for block in runbook.bash_blocks(body):
        assert not re.search(r"<[A-Za-z_]+>", block), block
        used = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", block))
        assert used <= allowed, used - allowed


def test_internal_links_are_valid():
    body = text()
    for target in re.findall(r"\]\(([^)\s]+)\)", body):
        if target.startswith(("http://", "https://")):
            continue
        file_part = target.partition("#")[0]
        assert (RUNBOOK.parent / file_part).exists(), target

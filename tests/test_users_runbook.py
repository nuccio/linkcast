"""Checks on the runbook of the users (``infra/users.md``, #260)."""

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = REPO_ROOT / "infra" / "users.md"

sys.path.insert(0, str(REPO_ROOT / "tests"))
import test_infra_runbook as runbook  # noqa: E402


def text() -> str:
    return RUNBOOK.read_text(encoding="utf-8")


def test_runbook_has_no_identifiers_and_no_placeholders_in_commands():
    body = text()
    assert runbook.identifier_problems(body) == []
    for block in runbook.bash_blocks(body):
        assert not re.search(r"<[A-Za-z_]+>", block), block
    assert not re.search(r"[\w.+-]+@(?!example\.com)[\w-]+\.(com|org|net|it)", body)

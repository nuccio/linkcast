"""Checks on the runbook of the digest connector (``infra/digest-connector.md``, #200)."""

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = REPO_ROOT / "infra" / "digest-connector.md"

sys.path.insert(0, str(REPO_ROOT / "tests"))
import test_infra_runbook as runbook  # noqa: E402


def text() -> str:
    return RUNBOOK.read_text(encoding="utf-8")


def test_runbook_has_no_identifiers_and_known_variables_only():
    body = text()
    assert runbook.identifier_problems(body) == []
    assert not re.search(r"[A-Za-z0-9_\-]{32,}", body)  # no long token-like value
    for block in runbook.bash_blocks(body):
        assert not re.search(r"<[A-Za-z_]+>", block), block
        used = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", block))
        assert used <= {"PROJECT_ID", "REGION"}, used


def test_internal_links_are_valid():
    for target in re.findall(r"\]\(([^)\s]+)\)", text()):
        if target.startswith(("http://", "https://")):
            continue
        assert (RUNBOOK.parent / target.partition("#")[0]).exists(), target


def test_the_switch_over_pauses_the_reader_and_can_go_back():
    body = text()
    assert "gcloud scheduler jobs pause linkcast-digest-reader-dev" in body
    assert "gcloud scheduler jobs resume linkcast-digest-reader-dev" in body
    assert "./pipeline-deploy.sh dev entry" in body
    assert "Always allow" in body

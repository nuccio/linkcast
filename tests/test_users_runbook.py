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


def section(title: str) -> str:
    body = text()
    start = body.index(f"### {title}")
    end = re.search(r"^##", body[start + 4 :], flags=re.MULTILINE)
    return body[start : start + 4 + end.start()]


def test_runbook_has_no_identifiers_and_no_placeholders_in_commands():
    body = text()
    assert runbook.identifier_problems(body) == []
    for block in runbook.bash_blocks(body):
        assert not re.search(r"<[A-Za-z_]+>", block), block
    assert not re.search(r"[\w.+-]+@(?!example\.com)[\w-]+\.(com|org|net|it)", body)


def test_internal_links_and_anchors_resolve():
    for target in re.findall(r"\]\(([^)\s]+)\)", text()):
        if target.startswith(("http://", "https://")):
            continue
        path, _, anchor = target.partition("#")
        page = (RUNBOOK.parent / path).resolve() if path else RUNBOOK
        assert page.exists(), target
        if anchor:
            headings = re.findall(r"^#+ (.+)$", page.read_text(encoding="utf-8"), flags=re.MULTILINE)
            slugs = {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in headings}
            assert anchor in slugs, target


def test_the_data_is_deleted_only_with_the_entry_closed_and_no_run_in_progress():
    block = section("Block B")
    order = [block.index(c) for c in ("stop --env dev", "executions list", "reset all --env dev", "start --env dev")]
    assert order == sorted(order)
    assert "cannot be undone" in block

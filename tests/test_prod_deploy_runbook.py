"""Checks on the runbook of the deploy of ``prod`` (``infra/prod-deploy.md``, #288)."""

import re
from pathlib import Path

import pytest

import test_infra_runbook as runbook

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = REPO_ROOT / "infra" / "prod-deploy.md"


def text() -> str:
    return RUNBOOK.read_text(encoding="utf-8")


def blocks() -> list[str]:
    return [re.sub(r"^ +", "", block, flags=re.MULTILINE) for block in re.findall(r"```bash\n(.*?)```", text(), re.DOTALL)]


def test_no_identifiers():
    assert runbook.identifier_problems(text()) == []


def test_internal_links_resolve():
    for target in re.findall(r"\]\((?!https?://)([^)]+)\)", text()):
        path, _, anchor = target.partition("#")
        file = (RUNBOOK.parent / path).resolve() if path else RUNBOOK
        assert file.is_file(), target
        if anchor:
            body = file.read_text(encoding="utf-8")
            assert anchor in {runbook.github_anchor(h) for h in re.findall(r"^#+ (.*)$", body, re.MULTILINE)}, target


@pytest.mark.parametrize("name", ["README.md", "infra/terraform.md", "infra/pipeline.md", "infra/ui.md", "CLAUDE.md"])
def test_the_runbook_is_linked(name):
    assert "prod-deploy.md" in (REPO_ROOT / name).read_text(encoding="utf-8")


def test_no_block_leaves_variables_in_the_window():
    """A raw gcloud command loads the files of prod inside parentheses, and names the project."""
    for block in blocks():
        if "set -a" not in block and not re.search(r"^gcloud ", block, re.MULTILINE):
            continue
        assert block.startswith("(\n") and block.rstrip().endswith("\n)"), block
        assert "set -a; source config/prod/gcp.env; source config/prod/app.env; set +a" in block, block
        for line in block.splitlines():
            if line.strip().startswith("gcloud "):
                assert '--project "$PROJECT_ID"' in line, line


def test_no_block_names_dev_or_changes_the_default_project():
    for block in blocks():
        assert "--env dev" not in block and "-dev" not in block and "config set" not in block, block


def test_the_first_user_is_created_before_anyone_opens_the_page():
    first = text().split("## Only the first time", 1)[1].split("## Every release", 1)[0]
    order = [
        "./gcp-deploy.sh --env prod", "./pipeline-deploy.sh --env prod\n", "./pipeline-deploy.sh --env prod ui-api ui",
        "**Add no principal**", "./pipeline-deploy.sh --env prod ui\n", "welcome publish", "--env prod --service-tokens",
        "### 10. Open the page", "scripts/send-link.sh --env prod",
    ]
    positions = [first.index(item) for item in order]
    assert positions == sorted(positions)
    assert "iap web add-iam-policy-binding" not in text()


def test_every_release_names_the_web_page_and_how_to_go_back():
    release = text().split("## Every release", 1)[1]
    assert "./pipeline-deploy.sh --env prod ui-api ui" in release
    assert "--to-revisions=" in release and "--to-latest" in release

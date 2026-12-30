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
        if "config/dev/" in block:
            continue  # the one download of step 5, checked below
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
        "./terraform.sh --env prod services apply", "./deploy.sh --env prod\n", "**Add no principal**", "welcome publish",
        "--env prod --service-tokens", "### 8. Open the page", "scripts/send-link.sh --env prod",
    ]
    positions = [first.index(item) for item in order]
    assert positions == sorted(positions)
    assert "iap web add-iam-policy-binding" not in text()


def test_every_release_runs_the_trigger_checks_and_tags():
    release = text().split("## Every release", 1)[1].split("## Going back", 1)[0]
    order = [
        "./terraform.sh --env prod foundations plan", "./terraform.sh --env prod foundations apply",
        "press **Run**", "press **Approve**", "./terraform.sh --env prod services plan",
        "./terraform.sh --env prod services apply", "`_SETTINGS` as `applied`",
        "git switch main && git pull --ff-only && ./linkcast-ctl.sh status --env prod",
        "./linkcast-ctl.sh verify --env prod", "Castamatic", "Generate release notes", "Publish release",
        "`verify` printed any `FAILED` line, create no tag",
    ]
    positions = [release.index(item) for item in order]
    assert positions == sorted(positions)
    assert "deploy.sh --env" not in release and "never paste them on GitHub" in release


def test_the_mac_stays_as_the_fallback():
    mac = text().split("## Releasing from the Mac", 1)[1].split("\n## ", 1)[0]
    for item in ("./deploy.sh --env prod\n", './deploy.sh --env prod --tag "$TAG"', "`applied`"):
        assert item in mac, item


def test_going_back_deploys_a_tag_and_closes():
    back = text().split("## Going back", 1)[1].split("\n## ", 1)[0]
    for item in (
        "git ls-remote --tags origin 'prod-*'", "`_TAG` as the tag", "`applied`",
        "git switch --detach FETCH_HEAD", "git switch main && git pull --ff-only && ./linkcast-ctl.sh verify --env prod",
        "./linkcast-ctl.sh stop --env prod", "changes to the data",
    ):
        assert item in back, item


def step(number: int) -> str:
    """One step of "Only the first time"."""
    first = text().split("## Only the first time", 1)[1].split("## Every release", 1)[0]
    return first.split(f"\n### {number}. ", 1)[1].split("\n### ", 1)[0]


def test_step_4_names_the_error_of_missing_oauth_credentials():
    body = step(4)
    assert "`Empty Google Account OAuth client ID(s)/secret(s)`" in body
    assert "Auto Generate Credentials" in body
    # Said once: step 8 points to step 4.
    assert text().count("Auto Generate Credentials") == 1


def test_step_5_is_the_only_one_that_loads_dev_and_it_only_reads():
    loading = [block for block in blocks() if "config/dev/" in block]
    assert len(loading) == 1 and loading[0] in [re.sub(r"^ +", "", b, flags=re.MULTILINE) for b in re.findall(r"```bash\n(.*?)```", step(5), re.DOTALL)]
    (block,) = loading
    assert block.startswith("(\n") and block.rstrip().endswith("\n)")
    (command,) = [line.strip() for line in block.splitlines() if "gcloud " in line]
    assert command.startswith('gcloud storage cp "gs://$BUCKET_NAME/welcome/welcome.txt" "$HOME/')
    assert command.endswith('--project "$PROJECT_ID"')


def test_step_7_checks_the_feed_with_no_build_and_no_token_in_an_argument():
    body = step(7)
    assert "deploy.sh" not in body and "gcloud" not in body
    # One block: pasting a second one would replace the address in the clipboard.
    (block,) = re.findall(r"```bash\n(.*?)```", body, re.DOTALL)
    assert block.index("./scripts/feed-url.sh --env prod || exit") < block.index("pbpaste")
    assert "--config -" in body and "pbpaste" in body and "--print" not in body

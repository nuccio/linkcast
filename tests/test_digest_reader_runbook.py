"""Checks on the runbook of the digest reader (``infra/digest-reader.md``, #151).

The runbook is run by hand by the maintainer. These checks keep its steps
present and in order, its links working, the grants of the issue in place, the
Notion token out of the terminal, and the repository free of identifiers.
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
ACCOUNT = '--member="serviceAccount:${DIGEST_SA}@${PROJECT_ID}.iam.gserviceaccount.com"'


def text() -> str:
    return RUNBOOK.read_text(encoding="utf-8")


def headings(markdown: str) -> list[str]:
    found, in_fence = [], False
    for line in markdown.splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        match = re.match(r"#{1,6} (.+)", line)
        if match and not in_fence:
            found.append(match.group(1))
    return found


def section(title: str) -> str:
    body = text()
    start = body.index(f"## Reader {STEPS.index(title) + 1}: {title}")
    following = re.search(r"^## ", body[start + 3 :], flags=re.MULTILINE)
    end = start + 3 + following.start() if following else len(body)
    return body[start:end]


def joined(markdown: str) -> str:
    return re.sub(r"\\\n\s*", " ", "\n".join(runbook.bash_blocks(markdown)))


def test_every_step_is_present_and_in_order():
    found = [h for h in headings(text()) if h.startswith("Reader ")]
    assert found == [f"Reader {n}: {title}" for n, title in enumerate(STEPS, start=1)]


def test_preconditions_name_the_limit_the_scheduler_api_and_the_budget():
    step = section("Preconditions")
    for needle in ("#14", "cloudscheduler.googleapis.com", "gcp.env", "config/dev.env", "budget",
                   "DIGEST_PARENT_PAGE_ID", "DIGEST_TITLE_PREFIX"):
        assert needle in step, needle


def test_notion_token_is_stored_without_printing_it():
    step = section("Notion integration")
    assert "Read content" in step
    commands = joined(step)
    assert "read -rs NOTION_TOKEN_VALUE" in commands
    assert 'gcloud secrets create "$NOTION_TOKEN_SECRET" --data-file=-' in commands
    assert "unset NOTION_TOKEN_VALUE" in commands
    assert "echo" not in commands
    assert "versions access" not in text()


def test_grants_are_the_four_of_the_issue_and_nothing_else():
    commands = joined(section("Service account and roles")) + "\n" + joined(section("Deploy"))
    grants = [line for line in commands.splitlines() if "add-iam-policy-binding" in line]
    assert len(grants) == 4, grants
    expected = [
        ("gcloud projects add-iam-policy-binding", "roles/workflows.invoker"),
        ("gcloud projects add-iam-policy-binding", "roles/datastore.user"),
        ('gcloud secrets add-iam-policy-binding "$NOTION_TOKEN_SECRET"', "roles/secretmanager.secretAccessor"),
        ("gcloud run services add-iam-policy-binding linkcast-digest-reader-dev", "roles/run.invoker"),
    ]
    for (command, role), line in zip(expected, grants):
        assert line.startswith(command), line
        assert f'--role="{role}"' in line, line
        assert ACCOUNT in line, line
    assert "allUsers" not in commands


def test_deploy_and_test_run_use_the_tools_of_the_repository():
    assert "./pipeline-deploy.sh dev digest-reader" in section("Deploy")
    run = joined(section("Test run"))
    assert 'gcloud scheduler jobs run linkcast-digest-reader-dev --location="$REGION"' in run
    assert "./linkcast-ctl.sh digest show --env dev" in run
    assert "nothing new" in section("Test run")


def test_manual_resend_and_removal():
    resend = section("Manual resend")
    assert "scripts/send-digest.sh" in resend and "gcloud scheduler jobs run" in resend
    removal = joined(section("Removal"))
    for needle in (
        "gcloud scheduler jobs delete linkcast-digest-reader-dev",
        "gcloud run services delete linkcast-digest-reader-dev",
        'gcloud secrets delete "$NOTION_TOKEN_SECRET"',
        'gcloud iam service-accounts delete "${DIGEST_SA}@',
        "./linkcast-ctl.sh reset digest --env dev",
    ):
        assert needle in removal, needle


def test_rotation_adds_a_version_without_printing_it():
    commands = joined(section("Rotation"))
    assert "read -rs NOTION_TOKEN_VALUE" in commands
    assert 'gcloud secrets versions add "$NOTION_TOKEN_SECRET" --data-file=-' in commands
    assert "./pipeline-deploy.sh dev digest-reader" in section("Rotation")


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


def test_notion_step_says_how_to_write_the_two_values_in_gcp_env():
    step = section("Notion integration")
    for needle in (
        'DIGEST_PARENT_PAGE_ID="<DIGEST_PARENT_PAGE_ID>"',
        'DIGEST_TITLE_PREFIX="<DIGEST_TITLE_PREFIX>"',
        "last 32",
        "one pair of quotes",
        "lowercase",
        "stops with the number of the line",
        "no `export`",
    ):
        assert needle in step, needle
    checks = joined(step)
    assert """grep -cE '^DIGEST_PARENT_PAGE_ID="([0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"$' gcp.env""" in checks
    assert """grep -cE '^DIGEST_TITLE_PREFIX="[^"@$`\\\\]+"$' gcp.env""" in checks
    # The checks count lines and never print a value.
    assert "grep -c" in checks and "cat gcp.env" not in checks
    assert step.index("DIGEST_PARENT_PAGE_ID") < step.index("Internal Integration Secret")


def test_scheduler_step_mentions_cloud_trace():
    body = text()
    start = body.index("cloudscheduler.googleapis.com")
    assert "Cloud Trace" in body[start : start + 600]

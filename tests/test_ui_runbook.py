"""Checks on the runbook of the web page (``infra/ui.md``, #15)."""

import re
from pathlib import Path

import test_infra_runbook as runbook

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = REPO_ROOT / "infra" / "ui.md"


def body() -> str:
    return RUNBOOK.read_text(encoding="utf-8")


def blocks() -> str:
    return "\n".join(runbook.bash_blocks(body()))


def test_the_runbook_has_no_identifiers_and_no_placeholders(monkeypatch):
    # The address of Google's own IAP agent, built from the project number.
    monkeypatch.setattr(runbook, "PROJECT_FORMS", runbook.PROJECT_FORMS | {"gcp-sa-iap"})
    assert runbook.identifier_problems(body()) == []
    assert not re.search(r"<[A-Z_]+>", blocks())


def test_it_says_who_runs_each_part():
    for heading in (
        "## Round 1: the maintainer", "## First deploy: a worker session",
        "## Round 2: the maintainer", "## Rollback: the maintainer",
    ):
        assert heading in body()


def test_every_role_of_the_design_is_granted():
    code = blocks()
    for role in ("roles/datastore.user", "roles/storage.objectUser", "roles/secretmanager.secretAccessor",
                 "roles/iam.serviceAccountUser", "roles/run.invoker", "roles/iap.httpsResourceAccessor"):
        assert role in code, role
    assert "allUsers" not in code and "--allow-unauthenticated" not in code
    assert "./pipeline-deploy.sh dev workflow entry step:extraction step:feed ui-api ui" in code


def grants() -> list[str]:
    return [line for line in blocks().splitlines() if "storage buckets add-iam-policy-binding" in line]


def test_the_storage_grants_are_limited_to_the_folder_of_dev():
    writers = [line for line in grants() if "roles/storage.objectUser" in line]
    assert len(writers) == 2
    for line in writers:
        assert "--condition=" in line and "/objects/dev/" in line


def test_the_template_of_the_welcome_episode_is_read_only_and_rolled_back():
    readers = [line for line in grants() if "roles/storage.objectUser" not in line]
    # The same command in Round 1 and in the rollout.
    assert len(readers) == 2 and len(set(readers)) == 1
    assert "roles/storage.objectViewer " in readers[0] and "/objects/welcome/')" in readers[0]
    assert "${UI_API_SA}@" in readers[0]
    removals = [line for line in blocks().splitlines() if "remove-iam-policy-binding" in line]
    assert sum("roles/storage.objectViewer --all" in line for line in removals) == 2


def test_the_rollout_of_267_is_in_order():
    section = body().split("## Rollout of #267")[1].split("\n## ")[0]
    steps = ("1. Role", "2. Template", "3. Deploy", "4. Real run")
    assert [section.index(f"| {s}") for s in steps] == sorted(section.index(f"| {s}") for s in steps)


def test_iap_is_given_on_the_frontend_and_only_removed_on_the_backend():
    commands = [line for line in blocks().splitlines() if "gcloud iap web" in line]
    assert any("add-iam-policy-binding" in c and "--service=linkcast-ui-dev " in c for c in commands)
    backend = [c for c in commands if "--service=linkcast-ui-api-dev" in c]
    assert len(backend) == 1 and "remove-iam-policy-binding" in backend[0]


def test_the_bookmark_sends_only_the_address_and_holds_no_token():
    lines = [line.strip() for line in body().splitlines() if "javascript:" in line]
    assert lines == [
        "javascript:void(window.open('https://<ADDRESS>/?url='+encodeURIComponent(location.href),'_blank','noreferrer'))"
    ]
    section = body()[body().index("## The bookmark") :]
    assert section.index("`linkcast-ui-address`") < section.index("javascript:")


def test_the_iphone_uses_a_shortcut_that_encodes_the_address():
    section = body().split("### On the iPhone")[1].split("\n## ")[0]
    assert "https://<ADDRESS>/?url=" in [line.strip() for line in section.splitlines()]
    assert section.index("**URL Encode**") < section.index("**Open URLs**")
    assert "javascript:" not in section

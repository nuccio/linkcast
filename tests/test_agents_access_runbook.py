"""Checks on the runbook of the agents' access (``infra/agents-access.md``, #233)."""

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = REPO_ROOT / "infra" / "agents-access.md"

sys.path.insert(0, str(REPO_ROOT / "tests"))
import test_infra_runbook as runbook  # noqa: E402

# The variables of gcp.env and config/dev.env, and the shell's own.
KNOWN = runbook.VARIABLES | {"HOME", "CLOUDSDK_CONFIG"}


def text() -> str:
    return RUNBOOK.read_text(encoding="utf-8")


def test_runbook_has_no_identifiers_and_known_variables_only():
    body = text()
    assert runbook.identifier_problems(body) == []
    assert not re.search(r"[A-Za-z0-9_\-]{32,}", body)  # no long token-like value
    assigned = {"role", "sa", "repo"}  # the loop variables
    for block in runbook.bash_blocks(body):
        assert not re.search(r"<[A-Za-z_]+>", block), block
        used = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", block))
        assert used <= KNOWN | assigned, used - KNOWN - assigned


def test_internal_links_are_valid():
    body = text()
    for target in re.findall(r"\]\(([^)\s]+)\)", body):
        if target.startswith(("http://", "https://")):
            continue
        file_part, _, anchor = target.partition("#")
        path = (RUNBOOK.parent / file_part).resolve()
        assert path.exists(), target
        if anchor:
            anchors = {runbook.github_anchor(h) for h in runbook.headings(path.read_text(encoding="utf-8"))}
            assert anchor in anchors, target


def test_the_first_setup_gives_only_the_roles_of_the_design():
    body = text()
    project_roles = (
        "roles/run.developer roles/workflows.editor roles/cloudbuild.builds.editor "
        "roles/logging.logWriter roles/logging.viewer roles/datastore.user roles/bigquery.jobUser"
    )
    assert body.count(project_roles) == 2  # the grants and the rollback
    for role in (
        "roles/iam.serviceAccountUser",
        "roles/artifactregistry.writer",
        "roles/storage.objectAdmin",
        "roles/storage.admin",
        "roles/iam.serviceAccountTokenCreator",
        "BigQuery Data Editor",
    ):
        assert role in body, role
    # Nothing here grants Secret Manager, IAM administration or billing.
    for role in ("secretmanager", "roles/owner", "roles/editor", "roles/iam.admin", "billing", "serviceAccountKeyAdmin"):
        assert role not in body, role
    # The storage grants are limited to dev/.
    assert body.count("objects/dev/") >= 2
    assert "--condition=None" in body
    # The impersonation is granted to the agents' Google account on AGENT_SA, nothing else.
    assert '--member="user:${AGENT_GOOGLE_ACCOUNT}" --role=roles/iam.serviceAccountTokenCreator' in body


def test_no_key_file_and_the_agents_configuration_is_impersonated():
    body = text()
    assert "keys create" not in body and "--key-file" not in body
    assert 'gcloud config set auth/impersonate_service_account "${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com"' in body
    assert 'CLOUDSDK_CONFIG="$HOME/.config/gcloud-agents" gcloud auth login "$AGENT_GOOGLE_ACCOUNT"' in body
    assert "--impersonate-service-account=" in body
    # Only the agents' configuration is ever named: never the owner's or the default one.
    for block in runbook.bash_blocks(body):
        for line in re.findall(r"^.*gcloud (?:auth|config).*$", block, flags=re.MULTILINE):
            if "CLOUDSDK_CONFIG" in line:
                assert 'CLOUDSDK_CONFIG="$HOME/.config/gcloud-agents"' in line, line
    assert "gcloud-owner" not in body


def test_the_rollback_stops_at_once_and_cleans_every_grant():
    body = text()
    assert 'gcloud iam service-accounts disable "${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com"' in body
    assert 'gcloud iam service-accounts enable "${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com"' in body
    rollback = body.split("## Stopping and rollback", 1)[1]
    assert "gcloud iam service-accounts delete" in rollback
    for command in (
        "gcloud projects remove-iam-policy-binding",
        "gcloud storage buckets remove-iam-policy-binding",
        "gcloud artifacts repositories remove-iam-policy-binding",
        "gcloud iam service-accounts remove-iam-policy-binding",
    ):
        assert command in rollback, command
    assert 'gcloud auth application-default revoke' in rollback and "gcloud auth revoke --all" in rollback
    assert 'rm -rf "$HOME/.config/gcloud-agents"' in rollback


def test_the_runbook_is_in_the_layout_and_in_the_loading_line_check():
    claude = (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert "`infra/agents-access.md`" in claude and "tests/test_agents_access_runbook.py" in claude
    assert "set -a; source gcp.env; source config/dev.env; set +a" in text()
    assert "AGENT_SA=linkcast-agent-dev" in (REPO_ROOT / "config" / "dev.env").read_text(encoding="utf-8").splitlines()

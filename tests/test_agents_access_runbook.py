"""Checks on the runbook of the agents' access (``infra/agents-access.md``, #233)."""

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = REPO_ROOT / "infra" / "agents-access.md"

sys.path.insert(0, str(REPO_ROOT / "tests"))
import test_infra_runbook as runbook  # noqa: E402

# The variables of config/dev/gcp.env and config/dev/app.env, and the shell's own.
KNOWN = runbook.VARIABLES | {"HOME", "CLOUDSDK_CONFIG"}


def text() -> str:
    return RUNBOOK.read_text(encoding="utf-8")


def test_runbook_has_no_identifiers_and_known_variables_only():
    body = text()
    assert runbook.identifier_problems(body) == []
    assert not re.search(r"[A-Za-z0-9_\-]{32,}", body)  # no long token-like value
    assigned = {"role", "sa", "repo", "COMMIT"}  # the loop variables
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
        "roles/logging.logWriter roles/logging.viewer roles/datastore.user roles/bigquery.jobUser "
        "roles/storage.bucketViewer"
    )
    assert body.count(project_roles) == 2  # the grants and the rollback
    for role in (
        "roles/iam.serviceAccountUser",
        "roles/artifactregistry.writer",
        "roles/storage.objectAdmin",
        "roles/storage.admin",  # only to remove it, from a project set up before #341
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
    assert "set -a; source config/dev/gcp.env; source config/dev/app.env; set +a" in text()
    assert "AGENT_SA=linkcast-agent-dev" in (REPO_ROOT / "config" / "dev" / "app.env").read_text(encoding="utf-8").splitlines()


def test_bucket_viewer_is_granted_and_rolled_back_and_its_reach_is_said():
    body = text()
    assert body.count("roles/storage.bucketViewer") >= 3  # the grant, the explanation and the rollback
    rollback = body.split("## Stopping and rollback", 1)[1]
    assert "roles/storage.bucketViewer" in rollback
    explanation = body.split("`roles/storage.bucketViewer` reads bucket metadata", 1)[1].split("\n\n", 1)[0]
    assert "no objects" in explanation and "prod" in explanation
    project = (REPO_ROOT / "docs" / "gcp-project.md").read_text(encoding="utf-8")
    assert "`roles/storage.bucketViewer` on the project" in project


def test_the_first_step_stops_on_an_empty_agents_google_account():
    first = text().split("## First setup", 1)[1].split("2. Create", 1)[0]
    load = first.index("source config/dev/gcp.env")
    assert ': "${AGENT_GOOGLE_ACCOUNT:?set AGENT_GOOGLE_ACCOUNT in config/dev/gcp.env}"' in first
    assert first.index(': "${AGENT_GOOGLE_ACCOUNT:?') > load


def test_the_login_is_checked_to_hold_only_the_agents_account_without_printing_it():
    body = text()
    login = body.index('gcloud auth login "$AGENT_GOOGLE_ACCOUNT"')
    check = body.index("gcloud auth list --format='value(account)'")
    assert check > login
    line = body[check - 120 : check + 200].splitlines()
    line = next(item for item in line if "gcloud auth list" in item)
    assert 'CLOUDSDK_CONFIG="$HOME/.config/gcloud-agents"' in line
    assert '== "$AGENT_GOOGLE_ACCOUNT"' in line and "echo ok" in line and "echo mismatch" in line
    assert "gcloud auth revoke --all" in body[check:].split("The file of application default", 1)[0]


def test_where_the_builds_write_is_stated():
    section = text().split("## Where the builds write", 1)[1].split("## Stopping and rollback", 1)[0]
    assert "gs://${PIPELINE_BUCKET}/dev/build/" in section
    assert "entry" in section and "AGENT_SA" in section


def test_the_leftovers_of_the_deploy_from_source_can_be_removed():
    assert "config/prod" not in "\n".join(runbook.bash_blocks(text()))  # its block is in prod-deploy.md
    """#341: optional, for the maintainer, and only after a second deploy from an image."""
    section = text().split("## Leftovers of the source deploy", 1)[1].split("\n## ", 1)[0]
    assert "second deploy" in section
    commands = "\n".join(runbook.bash_blocks(section))
    for command in (
        "gcloud artifacts repositories delete cloud-run-source-deploy",
        'gcloud storage rm --recursive "gs://run-sources-${PROJECT_ID}-${REGION}"',
        "--role=roles/storage.admin",
        "--role=roles/artifactregistry.writer",
    ):
        assert command in commands, command
    setup = text().split("## First setup", 1)[1].split("\n## ", 1)[0]
    assert "run-sources" not in setup and "cloud-run-source-deploy" not in setup


def test_reporting_a_real_run_is_described():
    section = text().split("## Reporting a real run", 1)[1].split("## Stopping and rollback", 1)[0]
    assert "scratchpad" in section and "last 20 lines" in section
    assert "<project>" in section and "<pipeline-bucket>" in section and "<url>" in section
    assert "deletes the log" in section


def test_a_mismatch_revokes_both_logins_and_run_6_is_recorded():
    body = text()
    remedy = body.split("On `mismatch`", 1)[1].split("The file of application default", 1)[0]
    assert "gcloud auth application-default revoke" in remedy and "gcloud auth revoke --all" in remedy
    assert "must also use the dedicated account" in remedy
    step9 = body.split("9. In a new worker session", 1)[1].split("## Where the builds write", 1)[0]
    assert "Run 6 showed" in step9 and "--set-secrets" in step9 and "Still untested" in step9 and "disabling `AGENT_SA`" in step9
    assert "`${TMPDIR:-/tmp}`" in body.split("## Reporting a real run", 1)[1]


def test_speech_to_text_has_its_grant_its_check_and_its_rollback():
    """``verify`` calls Speech-to-Text (#324): one API and one role."""
    body = text()
    section = body.split("## Speech-to-Text for verify", 1)[1].split("\n## ", 1)[0]
    enable, check, undo = runbook.bash_blocks(section)
    member = '--member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/speech.client'
    for block in (enable, check, undo):
        # Each block loads the variables by itself, in a subshell.
        assert block.strip().startswith("(") and block.strip().endswith(")")
        assert "set -a; source config/dev/gcp.env; source config/dev/app.env; set +a" in block
    assert "gcloud services enable speech.googleapis.com" in enable
    assert f"add-iam-policy-binding \"$PROJECT_ID\" {member} --condition=None" in enable
    assert 'gcloud services list --enabled' in check and "config.name=speech.googleapis.com" in check
    assert "bindings.role=roles/speech.client" in check
    assert f"remove-iam-policy-binding \"$PROJECT_ID\" {member} --condition=None" in undo
    assert "gcloud services disable speech.googleapis.com" in undo
    assert "roles/speech.editor" not in body
    assert f"{member} --condition=None" in body.split("## Stopping and rollback", 1)[1]
    assert "(agents-access.md#speech-to-text-for-verify)" in body.split("4. Storage", 1)[1].split("5. BigQuery", 1)[0]


def test_deploying_a_branch_holds_the_commands_and_the_tables():
    """The steps of a worker that deploys the branch of a reviewed PR to ``dev`` (#327)."""
    body = text()
    assert "except [Deploying a branch](agents-access.md#deploying-a-branch)" in body.split("\n## ", 1)[0]
    section = body.split("## Deploying a branch", 1)[1].split("\n## ", 1)[0]
    commands = "\n".join(runbook.bash_blocks(section))
    for command in (
        "./deploy.sh --env dev --branch issue/14/impl-1\n",
        "./deploy.sh --env dev --branch issue/14/impl-1 workflow step:mp3",
        "gcloud run services list --format='value(metadata.name,spec.template.spec.containers[0].image.basename())'",
        "gcloud workflows list --location=europe-west1 --format='value(name.basename(),labels.commit)'",
        """gh api "repos/{owner}/{repo}/commits/$COMMIT/pulls" --jq '.[] | "\\(.number) \\(.state) \\(.merged_at)"'""",
        "./linkcast-ctl.sh verify --env dev",
        "git rev-parse HEAD 'HEAD^{tree}'",
        "git rev-parse 'origin/main^{tree}'",
        "git switch --detach origin/main",
    ):
        assert command in commands, command
    for row in (
        "| `Dockerfile` (of the root), `src/linkcast/app.py`, `src/linkcast/feed.py` | `feed` |",
        "| `workflow.yaml` | `workflow` |",
        "| `src/linkcast/pipeline/entry/` (its `Dockerfile` included), except `users.py` | `entry` |",
        "| `entry/users.py` | `feed`, `entry`, `step:rewrite`, `ui-api`, `ui` |",
        "| `src/linkcast/pipeline/Dockerfile` | every `step:<name>` |",
        "| `src/linkcast/ui/Dockerfile` | `ui-api` and `ui` |",
        "| `extraction.py`, `rewrite.py`, `mp3.py`, `feed.py` of the pipeline | that step |",
        "| `src/linkcast/ui/frontend/`, `chrome-extension/` | `ui` |",
        "| `src/linkcast/ui/backend/` | `ui-api` |",
        "| Any other file that a service uses | every part that uses it; in doubt, all of them, `ui-api` and `ui` included |",
    ):
        assert row in section, row
    for rule in ("`Branch deploy: yes`", "**Merged.**", "**Sent back for a fix.**", "**Rejected or abandoned.**", "Equal", "Different"):
        assert rule in section, rule

"""Checks on the runbook of the GCP project (``infra/setup.md``).

The runbook is run by hand by the maintainer. These checks keep its internal links
working and the repository free of identifiers: no project id, bucket name,
service address or token.
"""

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = REPO_ROOT / "infra" / "setup.md"
GCP_DOC = REPO_ROOT / "docs" / "gcp-project.md"
TEST_MP3 = REPO_ROOT / "infra" / "test-episode.mp3"
ENV_EXAMPLE = REPO_ROOT / "config" / "dev" / "gcp.example.env"
CONFIG_FILES = [REPO_ROOT / "config" / env / "app.env" for env in ("dev", "prod")]
TERRAFORM_DIR = REPO_ROOT / "infra" / "terraform"
TERRAFORM_RUNBOOK = REPO_ROOT / "infra" / "terraform.md"
TERRAFORM_DEV_RUNBOOK = REPO_ROOT / "infra" / "terraform-dev.md"
# Never every file of the folder: the maintainer's gcp.env is there. The lock
# file holds only hashes of the provider.
TERRAFORM_FILES = [
    *sorted(path for path in TERRAFORM_DIR.rglob("*.tf") if ".terraform" not in path.parts),
    REPO_ROOT / "config" / "dev" / "gcp.example.env",
    REPO_ROOT / "config" / "prod" / "gcp.example.env",
    TERRAFORM_RUNBOOK,
    TERRAFORM_DEV_RUNBOOK,
]
# The published SHA-256 of the Terraform program, the one allowed long value.
TERRAFORM_SHA256 = {
    "1ec818694f4905a016f34daf131ea6e8a058d1c8fb031eca3b63a19d1f22d184",  # darwin_arm64
    "c020da3e2b9e6ab1484119034bfe4233aa2b1669fc10e2455edded020ccd0510",  # linux_amd64
}

PLACEHOLDERS = {
    "<PROJECT_ID>",
    "<BILLING_ACCOUNT_ID>",
    "<BUCKET_NAME>",
    "<SERVICE_URL>",
    "<FEED_TOKEN>",
}
BILLING_ACCOUNT_PATTERN = r"\b[0-9A-F]{6}-[0-9A-F]{6}-[0-9A-F]{6}\b"

GCP_VARIABLES = {
    "PROJECT_ID", "REGION", "BUCKET_NAME", "PIPELINE_BUCKET", "BILLING_ACCOUNT",
    "AGENT_GOOGLE_ACCOUNT", "TEST_USER",
    "UI_DOMAIN", "FEED_DOMAIN", "ENTRY_DOMAIN",
}
# The names of the secrets and of the service accounts, in config/<env>/app.env.
NAME_VARIABLES = {
    "FEED_TOKEN_SECRET", "API_SECRET_NAME",
    "FEED_SA", "STEP_SA", "WORKFLOW_SA", "ENTRY_SA", "AGENT_SA", "UI_SA", "UI_API_SA",
}
VARIABLES = GCP_VARIABLES | NAME_VARIABLES
READ_VALUES = {"FEED_TOKEN", "SERVICE_URL", "HOME"}

# The forms of the shell variables that stand for an identifier, with or
# without double quotes, and the Cloud Build bucket.
PROJECT_FORMS = {
    "<PROJECT_ID>", "$PROJECT_ID", "${PROJECT_ID}", "${PROJECT_ID:?}",
    "${var.PROJECT_ID}",  # the import ids of dev
}
BUCKET_FORMS = {
    "<BUCKET_NAME>",
    "$BUCKET_NAME",
    "${BUCKET_NAME}",
    "${BUCKET_NAME:?}",
    "<PIPELINE_BUCKET>",
    "$PIPELINE_BUCKET",
    "${PIPELINE_BUCKET}",
    "${PIPELINE_BUCKET:?}",
    "${PROJECT_ID}_cloudbuild",
    "${PROJECT_ID:?}_cloudbuild",
    "${PROJECT_ID:?}_${REGION:?}_cloudbuild",
    "run-sources-${PROJECT_ID}-${REGION}",
    "${NUMBER:?}-${REGION:?}-cloudbuild-logs",
}


def text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def headings(markdown: str) -> list[str]:
    found = []
    in_fence = False
    for line in markdown.splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        match = re.match(r"#{1,6} (.+)", line)
        if match and not in_fence:
            found.append(match.group(1))
    return found


def github_anchor(heading: str) -> str:
    result = re.sub(r"[^\w\- ]", "", heading.strip().lower())
    return result.replace(" ", "-")


def test_internal_links_are_valid():
    for path in (RUNBOOK, GCP_DOC, TERRAFORM_RUNBOOK, TERRAFORM_DEV_RUNBOOK):
        body = text(path)
        anchors = {github_anchor(h) for h in headings(body)}
        for target in re.findall(r"\]\(([^)\s]+)\)", body):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            file_part, _, anchor = target.partition("#")
            file = (path.parent / file_part).resolve()
            if file_part:
                assert file.exists(), target
            if anchor and not file_part:
                assert anchor in anchors, target
            elif anchor and file_part.endswith(".md"):
                assert anchor in {github_anchor(h) for h in headings(text(file))}, target


def test_placeholders_only():
    body = text(RUNBOOK)
    used = set(re.findall(r"<[A-Z_]+>", body))
    assert used <= PLACEHOLDERS, used - PLACEHOLDERS
    assert "<PROJECT_ID>" in used


def bash_blocks(markdown: str) -> list[str]:
    return re.findall(r"```bash\n(.*?)```", markdown, flags=re.DOTALL)


def test_gcp_example_has_the_variables_and_placeholders_only():
    body = text(ENV_EXAMPLE)
    assert identifier_problems(body) == []
    values = dict(re.findall(r'^(\w+)="?([^"\n]*)"?$', body, flags=re.MULTILINE))
    assert set(values) == GCP_VARIABLES
    assert values["PROJECT_ID"] == "<PROJECT_ID>"
    assert values["BUCKET_NAME"] == "<BUCKET_NAME>"
    assert values["PIPELINE_BUCKET"] == "<PIPELINE_BUCKET>"
    assert "export" not in re.sub(r"#.*", "", body)
    assert "FEED_TOKEN" not in re.sub(r"#.*", "", body)
    assert "SERVICE_URL" not in re.sub(r"#.*", "", body)


def clean(value: str) -> str:
    return value.strip("\"'")


def identifier_problems(body: str) -> list[str]:
    """Return one line per value that should be a variable or placeholder."""
    problems = []
    if re.search(r"run\.app\b", body):
        problems.append("service address")
    patterns = {
        "service account": (
            r"@([^\s@/\"']+?)\.iam\.gserviceaccount\.com",
            PROJECT_FORMS,
        ),
        "bucket": (r"gs://([^\s/]+)", BUCKET_FORMS),
        "AUDIO_BUCKET": (r"AUDIO_BUCKET=([^\s,]+)", BUCKET_FORMS),
        "--project": (r"--project[= ](\S+)", PROJECT_FORMS),
        "config project": (r"config set project (\S+)", PROJECT_FORMS),
        "image path": (r"-docker\.pkg\.dev/([^/\s]+)/", PROJECT_FORMS),
        "project binding": (
            r"projects (?:add|remove)-iam-policy-binding (\S+)",
            PROJECT_FORMS,
        ),
        "log name": (r"projects/([^/\s]+)/logs/", PROJECT_FORMS),
    }
    for name, (pattern, allowed) in patterns.items():
        for match in re.findall(pattern, body):
            if clean(match) not in allowed:
                problems.append(f"{name}: {clean(match)}")
    for name, placeholder in (
        ("PROJECT_ID", "<PROJECT_ID>"),
        ("BUCKET_NAME", "<BUCKET_NAME>"),
    ):
        # The line of an old setup.sh (export NAME=value) and of gcp.env (NAME=value).
        for match in re.findall(rf"^\s*(?:export )?{name}=(.*)$", body, flags=re.MULTILINE):
            # An empty value is a script's initialisation of its own variable.
            if clean(match) not in {placeholder, ""}:
                problems.append(f"export {name}: {clean(match)}")
    for match in re.findall(r"/feed/([^/\s\"]*)/", body):
        if match not in {"<FEED_TOKEN>", "$FEED_TOKEN", "wrong-token", ""}:
            problems.append(f"feed token: {match}")
    if re.search(BILLING_ACCOUNT_PATTERN, body):
        problems.append("billing account")
    # The form of the id that infra/terraform.md generates for prod.
    for match in re.findall(r"linkcast-prod-[0-9a-f]{6}", body):
        problems.append(f"project id: {match}")
    stripped = re.sub(r"https?://\S+", "", body)
    if re.search(r"[A-Za-z0-9_-]{32,}", stripped):
        problems.append("token-like string")
    return problems


def test_no_identifiers_or_tokens():
    # The identifier checks cover the template of gcp.env and the config files too.
    for path in (RUNBOOK, GCP_DOC, ENV_EXAMPLE, *CONFIG_FILES):
        assert identifier_problems(text(path)) == [], path


def terraform_text(path: Path) -> str:
    """The file without what looks like an identifier and is not one."""
    body = text(path)
    for digest in TERRAFORM_SHA256:
        body = body.replace(digest, "")
    body = re.sub(r"\bgoogle_[a-z0-9_]+", "", body)  # names of resource types
    # The digest that pins the step image of the release trigger (#356).
    body = re.sub(r"(google-cloud-cli:[\d.]+-slim@sha256:)[0-9a-f]{64}", r"\1", body)
    # The runbook builds the id of a new project and its bucket names from it.
    body = re.sub(r'^(PROJECT_ID|BUCKET_NAME|PIPELINE_BUCKET)="\$\{NEW_ID\}(-feed|-pipeline)?"$', "", body, flags=re.MULTILINE)
    # The services: IAP's own account and the address of the page, built from the
    # project number; the accounts, built from the project variable; Google's
    # sample image; two long names of the provider.
    for harmless in (
        "@gcp-sa-iap.iam.gserviceaccount.com",
        "@${var.project_id}.iam.gserviceaccount.com",
        "${var.region}.run.app",
        "us-docker.pkg.dev/cloudrun/container/hello",
        "max_instance_request_concurrency",
        "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST",
    ):
        body = body.replace(harmless, "")
    return body.replace('gs://${PROJECT_ID}-tfstate"', '"')  # the state bucket


@pytest.mark.parametrize("path", TERRAFORM_FILES, ids=lambda p: p.relative_to(REPO_ROOT).as_posix())
def test_no_identifiers_in_the_terraform_files(path):
    assert identifier_problems(terraform_text(path)) == []


def test_the_billing_account_check_catches_an_account():
    assert "billing account" in identifier_problems('BILLING_ACCOUNT="01ABCD-234EF5-6789AB"\n')
    assert identifier_problems('BILLING_ACCOUNT="<BILLING_ACCOUNT>"\n') == []


def test_the_project_id_check_catches_an_id_of_the_generated_form():
    real = "linkcast-" + "prod-" + "a1b2c3"
    for body in (f'project = "{real}"\n', f'NEW_ID="{real}"\n'):
        assert f"project id: {real}" in identifier_problems(body)
    assert identifier_problems('NEW_ID="linkcast-prod-$(openssl rand -hex 3)"\n') == []


def test_identifier_check_fails_on_real_looking_values():
    sample = (
        "gcloud config set project linkcast-123456\n"
        "docker push europe-west1-docker.pkg.dev/linkcast-123456/linkcast/x:v1\n"
        "--set-env-vars=AUDIO_BUCKET=my-real-bucket,AUDIO_PREFIX=test/\n"
        "gcloud projects add-iam-policy-binding linkcast-123456 --member=x\n"
        "curl https://linkcast-abc123-ew.a.run.app/feed/abc/feed.xml\n"
        "gcloud storage cp x gs://my-real-bucket/test/x.mp3\n"
        "linkcast-run@linkcast-123456.iam.gserviceaccount.com\n"
        "gcloud run deploy --project=linkcast-123456\n"
        'filter logName="projects/linkcast-123456/logs/run.googleapis.com%2Frequests"\n'
        'gcloud storage rm "gs://linkcast-123456_cloudbuild"\n'
        'gcloud config set project "linkcast-123456"\n'
        'gcloud storage cp x "gs://my-real-bucket/x"\n'
        'AUDIO_BUCKET="$BUCKET_NAME",x AUDIO_BUCKET=real-b,y\n'
        'export PROJECT_ID="linkcast-123456"\n'
        "export BUCKET_NAME=my-real-bucket\n"
        'PROJECT_ID="linkcast-654321"\n'
        "BUCKET_NAME=another-real-bucket\n"
    )
    problems = identifier_problems(sample)
    for expected in (
        "config project: linkcast-123456",
        "image path: linkcast-123456",
        "AUDIO_BUCKET: my-real-bucket",
        "project binding: linkcast-123456",
        "service address",
        "feed token: abc",
        "bucket: my-real-bucket",
        "service account: linkcast-123456",
        "--project: linkcast-123456",
        "log name: linkcast-123456",
        "bucket: linkcast-123456_cloudbuild",
        "config project: linkcast-123456",
        "bucket: my-real-bucket",
        "AUDIO_BUCKET: real-b",
        "export PROJECT_ID: linkcast-123456",
        "export BUCKET_NAME: my-real-bucket",
        "export PROJECT_ID: linkcast-654321",
        "export BUCKET_NAME: another-real-bucket",
    ):
        assert expected in problems, expected


def test_identifier_check_accepts_the_variable_forms():
    sample = (
        'gcloud config set project "$PROJECT_ID"\n'
        'gcloud storage buckets create "gs://$BUCKET_NAME" --location="$REGION"\n'
        "gcloud storage rm gs://${BUCKET_NAME}/x\n"
        'gcloud storage rm --recursive "gs://${PROJECT_ID}_cloudbuild"\n'
        '--set-env-vars="AUDIO_BUCKET=$BUCKET_NAME,AUDIO_PREFIX=test/"\n'
        '--member="serviceAccount:${FEED_SA}@${PROJECT_ID}.iam.gserviceaccount.com"\n'
        'gcloud projects add-iam-policy-binding "${PROJECT_ID}" --member=x\n'
        'docker push "${REGION}-docker.pkg.dev/$PROJECT_ID/linkcast/linkcast:v1"\n'
        'logName="projects/$PROJECT_ID/logs/run.googleapis.com%2Frequests"\n'
        "linkcast-run@${PROJECT_ID}.iam.gserviceaccount.com\n"
        'gcloud storage rm --recursive "gs://${BUCKET_NAME:?}" "gs://${PROJECT_ID:?}_cloudbuild"\n'
        'PROJECT_ID="<PROJECT_ID>"\nBUCKET_NAME="<BUCKET_NAME>"\n'
        'curl "$SERVICE_URL/feed/$FEED_TOKEN/feed.xml"\n'
    )
    assert identifier_problems(sample) == []


def test_token_like_check_catches_a_token():
    sample = "token K3j9dLq2Xv8mN1pR5tYw7zA4cB6eF0hG_iU-oS"
    assert "token-like string" in identifier_problems(sample)


# ---------------------------------------------------------------- the grants, now in Terraform


def foundations(name: str) -> str:
    return text(TERRAFORM_DIR / "foundations" / name)


def bucket_grants() -> dict[str, dict[str, str]]:
    """The grants on the two buckets, read from access.tf."""
    body = foundations("access.tf")
    body = body[body.index("bucket_grants = {") : body.index('resource "google_service_account"')]
    grants = {}
    for name, grant in re.findall(r"^    (\w+) = \{\n(.*?)^    \}", body, flags=re.MULTILINE | re.DOTALL):
        grants[name] = {
            "account": re.search(r'account\s*=\s*"(\w+)"', grant).group(1),
            "bucket": re.search(r"google_storage_bucket\.(\w+)\.name", grant).group(1),
            "role": re.search(r'role\s*=\s*"([^"]+)"', grant).group(1),
            "expression": re.search(r"expression\s*=\s*(.+)$", grant, flags=re.MULTILINE).group(1).strip(),
        }
    return grants


def project_grants() -> set[tuple[str, str]]:
    """The (account, role) pairs on the project, read from access.tf."""
    return set(re.findall(r'\{ account = "(\w+)", role = "([^"]+)" \}', foundations("access.tf")))


def condition(name: str) -> str:
    return re.search(rf'^  {name}\s*=\s*"(.*)"$', foundations("access.tf"), flags=re.MULTILINE).group(1)


def test_the_conditions_of_the_storage_grants():
    path = "resource.name.startsWith('projects/_/buckets/${google_storage_bucket.%s.name}/objects/%s/')"
    assert condition("feed_objects") == path % ("feed", "${var.environment}")
    assert condition("pipeline_objects") == path % ("pipeline", "${var.environment}")
    assert condition("welcome_objects") == path % ("feed", "welcome")
    assert condition("list_bucket") == "resource.type == 'storage.googleapis.com/Bucket' || "


# ---------------------------------------------------------------- the runbook of dev (#345)


def dev_runbook() -> str:
    return text(TERRAFORM_DEV_RUNBOOK)


def step(number: int) -> str:
    return re.split(rf"^### {number}\. ", dev_runbook(), flags=re.MULTILINE)[1].split("\n## ")[0].split("\n### ")[0]


def test_the_dev_plan_imports_adds_and_changes_what_was_read():
    assert "Plan: 16 to import, 29 to add, 10 to change, 0 to destroy." in step(7)
    assert "16 imported, 29 added, 10 changed, 0 destroyed." in step(8)


def test_no_block_destroys_or_imports_with_a_command():
    for body in (text(TERRAFORM_RUNBOOK), dev_runbook()):
        assert not re.search(r"terraform (destroy|import|state)\b", "\n".join(bash_blocks(body)))


def test_each_runbook_holds_the_commands_of_its_environment_only():
    """A page with both let the blocks of prod be pasted for dev."""
    for body, env, other in (
        (dev_runbook(), "dev", "prod"),
        (text(TERRAFORM_RUNBOOK), "prod", "dev"),
    ):
        blocks = "\n".join(bash_blocks(body))
        assert f"config/{env}/" in blocks and f"--env {env}" in blocks
        assert f"config/{other}" not in blocks and f"terraform/{other}" not in blocks
        assert f"--env {other}" not in blocks


def test_terraform_runs_through_the_script():
    """The script reads the values itself, so no window holds those of another project."""
    for body in (dev_runbook(), text(TERRAFORM_RUNBOOK)):
        assert not re.search(r"terraform (init|plan|apply)\b(?!\.sh)", "\n".join(bash_blocks(body)))


def test_the_plan_comes_before_the_apply():
    assert "git switch main && git pull --ff-only" in step(7)
    assert "./terraform.sh --env dev foundations plan" in step(7)
    assert "./terraform.sh --env dev foundations apply" in step(8)


def services_import() -> str:
    return dev_runbook().split("## `dev`: import the services, once")[1].split("\n## ")[0]


def test_the_import_of_the_services_plans_from_the_branch_and_applies_from_main():
    before, after = services_import().split("### b. After the merge")
    assert "git switch --detach origin/issue/350/impl-1" in before
    assert "./terraform.sh --env dev services plan" in before and "services apply" not in before
    assert "9 to import, 10 to add" in before and "**Stop**" in before
    assert "will be created" in before
    after = after.split("### c. Going back")[0]
    assert after.index("git switch main && git pull --ff-only") < after.index("services apply")
    assert_recreates_the_workflow(after, "dev")


def test_the_import_of_the_services_of_prod_recreates_the_workflow_after_the_foundations():
    part = text(TERRAFORM_RUNBOOK).split("## `prod`: import the services, once")[1].split("\n## ")[0]
    assert "9 to import, 10 to add" in part and "will be created" in part
    assert part.index("foundations apply") < part.index("services plan") < part.index("linkcast-ctl.sh stop")
    assert_recreates_the_workflow(part, "prod")


def assert_recreates_the_workflow(section: str, env: str) -> None:
    commands = "\n".join(bash_blocks(section))
    order = (
        f"linkcast-ctl.sh stop --env {env}",
        f"gcloud workflows executions list linkcast-episode-{env}",
        f"gcloud workflows delete linkcast-episode-{env}",
        f"./terraform.sh --env {env} services apply",
        f"linkcast-ctl.sh start --env {env}",
        f"./terraform.sh --env {env} services plan",
    )
    places = [commands.rindex(command) for command in order]
    assert places == sorted(places), places
    assert commands.index("git status --short") < commands.index(f"gcloud workflows delete linkcast-episode-{env}")
    assert "state=(ACTIVE QUEUED)" in commands
    # The code must not change between the plan that was read and the apply.
    stop = commands.rindex(f"linkcast-ctl.sh stop --env {env}")
    plan = commands.rindex(f"./terraform.sh --env {env} services plan", 0, stop)
    assert "git pull" not in commands[plan : commands.rindex(f"./terraform.sh --env {env} services apply")]
    assert "--quiet" not in commands and " -q " not in commands
    assert "9 imported, 10 added, 0 destroyed" in section and "`409`" in section
    other = "prod" if env == "dev" else "dev"
    assert not re.search(rf"--env {other}\b|config/{other}/|linkcast-[\w-]+-{other}\b", commands)


def test_dev_enables_the_apis_of_the_module_and_the_two_to_start():
    declared = re.findall(r'"([a-z]+\.googleapis\.com)"', foundations("apis.tf"))
    command = re.search(r"^gcloud services enable (.+)$", step(3), flags=re.MULTILINE).group(1)
    expected = [*declared, "cloudresourcemanager.googleapis.com", "cloudbilling.googleapis.com"]
    assert sorted(re.findall(r"\S+\.googleapis\.com", command)) == sorted(expected)


def test_the_tables_to_compare_hold_the_grants_of_the_module():
    accounts = {"feed": "FEED_SA", "step": "STEP_SA", "workflow": "WORKFLOW_SA", "entry": "ENTRY_SA", "ui_api": "UI_API_SA"}
    section = step(6)
    listed = set(re.findall(r"^\| `(\w+_SA)` \| `(roles/[\w.]+)` \|$", section, flags=re.MULTILINE))
    assert listed == {(accounts[account], role) for account, role in project_grants()}
    rows = re.findall(r"^\| (Feed|Pipeline) \| `(\w+_SA)` \| `(roles/[\w.]+)` \|", section, flags=re.MULTILINE)
    assert sorted(rows) == sorted(
        (grant["bucket"].title(), accounts[grant["account"]], grant["role"]) for grant in bucket_grants().values()
    )
    assert len(listed) == len(rows) == 7


def test_going_back_in_dev_checks_the_project_before_changing_it():
    """A window of prod must never run the commands: load, look, stop, then change."""
    part = dev_runbook().split("## Going back in `dev`")[1].split("\n## A new")[0]
    part = re.sub(r"^  ", "", part, flags=re.MULTILINE)  # blocks inside a list
    changes = [m for m in re.finditer(r"```bash\n(.*?)```", part, flags=re.DOTALL) if re.search(r"gcloud .* update ", m[1])]
    assert changes
    for change in changes:
        assert "set -a" not in change[1]
        before = list(re.finditer(r"```bash\n(.*?)```", part[: change.start()], flags=re.DOTALL))[-1]
        assert before[1].startswith("cd ~/Dev/LinkCast\n") and 'echo "$PROJECT_ID"' in before[1]
        assert "source config/dev/gcp.env" in before[1]
        assert "stop" in part[before.end() : change.start()]


def test_test_episode_is_a_short_small_mp3():
    data = TEST_MP3.read_bytes()
    assert len(data) < 200 * 1024
    assert data[0] == 0xFF and data[1] & 0xE0 == 0xE0  # MPEG frame sync
    assert 8 <= len(data) / (32000 / 8) <= 12  # about 10 seconds at 32 kbps

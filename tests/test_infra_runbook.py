"""Checks on the runbook of the GCP project (``infra/setup.md``).

The runbook is run by hand by the maintainer. These checks keep its twelve
steps present and in order, its internal links working, and the repository
free of identifiers: no project id, bucket name, service address or token.
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = REPO_ROOT / "infra" / "setup.md"
GCP_DOC = REPO_ROOT / "docs" / "gcp-project.md"
TEST_MP3 = REPO_ROOT / "infra" / "test-episode.mp3"
ENV_EXAMPLE = REPO_ROOT / "gcp.example.env"
CONFIG_FILES = [REPO_ROOT / "config" / "dev.env", REPO_ROOT / "config" / "prod.env"]
STORAGE_SOURCE = REPO_ROOT / "src" / "linkcast" / "storage.py"

STEPS = [
    "Budget with alerts",
    "Enable the APIs",
    "Logging exclusion for the request log",
    "Service account",
    "Bucket",
    "Firestore",
    "Secret with the feed token",
    "Upload the test episode and the cover",
    "Artifact Registry and image",
    "Deploy the service",
    "Checks from the shell",
    "Castamatic test (PA16)",
]

PLACEHOLDERS = {
    "<PROJECT_ID>",
    "<BILLING_ACCOUNT_ID>",
    "<BUCKET_NAME>",
    "<SERVICE_URL>",
    "<FEED_TOKEN>",
}

GCP_VARIABLES = {
    "PROJECT_ID", "REGION", "BUCKET_NAME", "PIPELINE_BUCKET",
    "DIGEST_PARENT_PAGE_ID", "DIGEST_TITLE_PREFIX",
}
# The names of the secrets and of the service accounts, in config/<env>.env.
NAME_VARIABLES = {
    "FEED_TOKEN_SECRET", "API_SECRET_NAME", "NOTION_TOKEN_SECRET",
    "FEED_SA", "STEP_SA", "WORKFLOW_SA", "ENTRY_SA", "DIGEST_SA",
}
VARIABLES = GCP_VARIABLES | NAME_VARIABLES
READ_VALUES = {"FEED_TOKEN", "SERVICE_URL", "HOME"}

# The forms of the shell variables that stand for an identifier, with or
# without double quotes, and the Cloud Build bucket.
PROJECT_FORMS = {"<PROJECT_ID>", "$PROJECT_ID", "${PROJECT_ID}", "${PROJECT_ID:?}"}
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


def test_every_step_is_present_and_in_order():
    found = [h for h in headings(text(RUNBOOK)) if h.startswith("Step ")]
    expected = [f"Step {n}: {title}" for n, title in enumerate(STEPS, start=1)]
    assert found == expected


def test_runbooks_name_a_shell_and_its_prerequisites():
    for path in (RUNBOOK, REPO_ROOT / "infra" / "pipeline.md"):
        body = text(path)
        lowered = body.lower()
        for phrase in ("in cloud shell", "from cloud shell", "cloud shell session"):
            assert phrase not in lowered, f"{path.name}: {phrase}"
        start = body.split("\n## ", 1)[0]
        for needle in (
            "logged in with `gcloud`",
            "Cloud Shell, or the owner's own terminal",
            "`AGENT_ROLE` is empty",
            "Google Cloud SDK",
            "`bq`",
            "`jq`",
            "`gcp.env` and `config/dev.env` loaded",
        ):
            assert needle in start, f"{path.name}: {needle}"


def test_logging_exclusion_comes_before_the_first_deploy():
    body = text(RUNBOOK)
    assert body.index("## Step 3:") < body.index("gcloud run deploy")


def test_runbook_never_asks_to_disable_cloud_trace():
    body = text(RUNBOOK)
    assert "gcloud services disable cloudtrace" not in body
    assert "Cloud Trace off" not in body
    assert "must stay off" not in body


def test_design_choices_are_stated():
    body = text(RUNBOOK)
    for needle in (
        "europe-west1",
        "$5",
        "50% actual, 90% actual, 100% actual and 100% forecasted",
        "roles/datastore.user",
        "--max-instances=1",
        "## Teardown",
    ):
        assert needle in body, needle


def test_checks_expect_the_right_statuses():
    body = text(RUNBOOK)
    assert "`200`, `206`, then `404` five times, then `200 image/png`, then `404` twice" in body


def test_cover_upload_and_checks():
    body = text(RUNBOOK)
    step8 = body[body.index("## Step 8:") : body.index("## Step 9:")]
    step11 = body[body.index("## Step 11:") : body.index("## Step 12:")]
    default = re.search(
        r'^DEFAULT_COVER_FILE = "([^"]+)"$', text(STORAGE_SOURCE), flags=re.MULTILINE
    ).group(1)
    upload = (
        'gcloud storage cp assets/cover-art/linkcast-cover-3000.png '
        f'"gs://$BUCKET_NAME/dev/{default}"'
    )
    assert upload in step8
    assert (REPO_ROOT / "assets" / "cover-art" / "linkcast-cover-3000.png").exists()
    assert f'"$SERVICE_URL/feed/$FEED_TOKEN/{default}"' in step11
    assert "%{http_code} %{content_type}" in step11
    assert f'"$SERVICE_URL/feed/wrong-token/{default}"' in step11
    assert '"$SERVICE_URL/feed/$FEED_TOKEN/test-episode.mp3"' in step11
    assert "## Changing the cover" in body


def test_updating_the_service_section():
    body = text(RUNBOOK)
    assert "## Updating the service" in body
    assert body.index("## Step 12:") < body.index("## Updating the service")
    assert body.index("## Updating the service") < body.index("## Regenerating the token")
    section = body[
        body.index("## Updating the service") : body.index("## Regenerating the token")
    ]
    assert "./gcp-deploy.sh" in section
    assert "gcloud auth revoke" not in section
    assert "`confirm`" in section
    cover = body[body.index("## Changing the cover") : body.index("## Teardown")]
    assert "./gcp-deploy.sh" in cover
    assert "(#updating-the-service)" in cover
    assert "gcp-deploy.sh" in body[: body.index("## Before you start")]


def test_internal_links_are_valid():
    for path in (RUNBOOK, GCP_DOC):
        body = text(path)
        anchors = {github_anchor(h) for h in headings(body)}
        for target in re.findall(r"\]\(([^)\s]+)\)", body):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            file_part, _, anchor = target.partition("#")
            if file_part:
                assert (path.parent / file_part).resolve().exists(), target
            elif anchor:
                assert anchor in anchors, target


def test_placeholders_only():
    body = text(RUNBOOK)
    used = set(re.findall(r"<[A-Z_]+>", body))
    assert used <= PLACEHOLDERS, used - PLACEHOLDERS
    assert "<PROJECT_ID>" in used


def bash_blocks(markdown: str) -> list[str]:
    return re.findall(r"```bash\n(.*?)```", markdown, flags=re.DOTALL)


def test_bash_blocks_use_only_known_variables_and_no_placeholders():
    blocks = bash_blocks(text(RUNBOOK))
    assert blocks
    for block in blocks:
        assert not re.search(r"<[A-Z_]+>", block), block
        used = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", block))
        assert used <= VARIABLES | READ_VALUES, used - VARIABLES - READ_VALUES


def test_runbook_has_no_trace_of_the_old_branch_model():
    body = text(RUNBOOK)
    assert "issue/1/base" not in body
    assert "final PR" not in body


def test_runbook_holds_the_pieces_of_the_first_run():
    body = text(RUNBOOK)
    step9 = body[body.index("## Step 9:") : body.index("## Step 10:")]
    assert step9.index("cat > \"$HOME/cleanup.json\" <<'EOF'") < step9.index(
        "set-cleanup-policies"
    )
    teardown = body[body.index("## Teardown") :]
    assert "gcloud builds submit" in step9
    for part in (step9, teardown):
        assert "gcloud services disable cloudbuild.googleapis.com" in part
        assert 'gcloud storage rm --recursive "gs://${PROJECT_ID:?}_cloudbuild"' in part
    assert "--replication-policy=user-managed" in body
    step10 = body[body.index("## Step 10:") : body.index("## Step 11:")]
    assert "autoscaling.knative.dev/maxScale" in step10
    assert step10.index("gcloud run deploy") < step10.index("maxScale")
    assert 'logName="projects/$PROJECT_ID/logs/' in body
    assert "printf '%s\\n'" in body


def test_gcp_example_has_the_variables_and_placeholders_only():
    body = text(ENV_EXAMPLE)
    assert identifier_problems(body) == []
    values = dict(re.findall(r'^(\w+)="?([^"\n]*)"?$', body, flags=re.MULTILINE))
    assert set(values) == GCP_VARIABLES
    assert values["PROJECT_ID"] == "<PROJECT_ID>"
    assert values["BUCKET_NAME"] == "<BUCKET_NAME>"
    assert values["PIPELINE_BUCKET"] == "<PIPELINE_BUCKET>"
    assert values["DIGEST_PARENT_PAGE_ID"] == "<DIGEST_PARENT_PAGE_ID>"
    assert values["DIGEST_TITLE_PREFIX"] == "<DIGEST_TITLE_PREFIX>"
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
    stripped = re.sub(r"https?://\S+", "", body)
    if re.search(r"[A-Za-z0-9_-]{32,}", stripped):
        problems.append("token-like string")
    return problems


def test_no_identifiers_or_tokens():
    # The identifier checks cover the template of gcp.env and the config files too.
    for path in (RUNBOOK, GCP_DOC, ENV_EXAMPLE, *CONFIG_FILES):
        assert identifier_problems(text(path)) == [], path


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


def test_test_episode_is_a_short_small_mp3():
    data = TEST_MP3.read_bytes()
    assert len(data) < 200 * 1024
    assert data[0] == 0xFF and data[1] & 0xE0 == 0xE0  # MPEG frame sync
    assert 8 <= len(data) / (32000 / 8) <= 12  # about 10 seconds at 32 kbps


def test_runbooks_brace_variables_before_a_colon():
    """In zsh, "$NAME:x" reads :x as a history modifier, so the runbooks brace it."""
    pattern = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*:")
    for path in (REPO_ROOT / "infra" / "pipeline.md", RUNBOOK):
        for number, line in enumerate(text(path).splitlines(), start=1):
            assert not pattern.search(line), f"{path.name}:{number}: {line}"


def test_runbook_uses_the_names_of_the_dev_environment():
    body = text(RUNBOOK)
    step = {
        int(n): part
        for n, part in re.findall(
            r"^## Step (\d+):(.*?)(?=^## )", body, flags=re.MULTILINE | re.DOTALL
        )
    }
    # The names come from config/dev.env, which holds the names in use today.
    config = (REPO_ROOT / "config" / "dev.env").read_text(encoding="utf-8")
    assert "\nFEED_SA=linkcast-feed-dev\n" in config
    assert "\nFEED_TOKEN_SECRET=feed-token-dev\n" in config
    assert 'service-accounts create "$FEED_SA"' in step[4]
    assert 'gcloud secrets create "$FEED_TOKEN_SECRET"' in step[7]
    assert "serviceAccount:${FEED_SA}@${PROJECT_ID}.iam.gserviceaccount.com" in step[7]
    assert '"gs://$BUCKET_NAME/dev/test-episode.mp3"' in step[8]
    for needle in (
        "gcloud run deploy linkcast-feed-dev",
        '--service-account="${FEED_SA}@${PROJECT_ID}.iam.gserviceaccount.com"',
        "AUDIO_PREFIX=dev/,FEED_TITLE=LinkCast (dev)",
        '--set-secrets="FEED_TOKEN=${FEED_TOKEN_SECRET}:latest"',
        "--allow-unauthenticated",
        '--image="${REGION}-docker.pkg.dev/${PROJECT_ID}/linkcast/linkcast:v1"',
    ):
        assert needle in step[10], needle
    assert "LinkCast (dev)" in step[12]
    # The feed service has no Firestore role until a feed reads Firestore (#13).
    assert "projects add-iam-policy-binding" not in step[6]
    assert "./gcp-deploy.sh dev" in body

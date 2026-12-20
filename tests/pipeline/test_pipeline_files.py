"""Checks on the text of the workflow, the deploy script and the runbook of the pipeline.

They read files and run only ``bash -n``: a session never runs the deploy script.
"""

import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "src" / "linkcast" / "pipeline"
WORKFLOW = PIPELINE / "workflow.yaml"
SCRIPT = REPO_ROOT / "pipeline-deploy.sh"
RUNBOOK = REPO_ROOT / "infra" / "pipeline.md"
STEPS = ["extraction", "rewrite", "audio", "mp3", "feed"]

sys.path.insert(0, str(REPO_ROOT / "tests"))
import test_infra_runbook as runbook  # noqa: E402


def script_code() -> str:
    lines = SCRIPT.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#"))


def command(text: str, start: str) -> str:
    """The shell command that begins with ``start``, with its continuation lines joined."""
    match = re.search(rf"^\s*{re.escape(start)}.*?(?<!\\)$", text, flags=re.MULTILINE | re.DOTALL)
    assert match, start
    return re.sub(r"\\\n\s*", " ", match.group(0))


def test_workflow_lists_the_six_steps_in_order():
    text = WORKFLOW.read_text(encoding="utf-8")
    lists = re.findall(r"step_list: \[([^\]]*)\]", text)
    assert len(lists) == 1
    assert [name.strip() for name in lists[0].split(",")] == STEPS
    for name in STEPS:
        assert f"STEP_URL_{name.upper()}" in script_code()


def test_workflow_is_the_only_writer_of_the_run():
    text = WORKFLOW.read_text(encoding="utf-8")
    for needle in (
        "documents.createDocument",
        "documents.patch",
        "tabledata.insertAll",
        "objects.insert",
        "mock_reject",
        "STEP_RETRY_WAIT_SECONDS",
    ):
        assert needle in text, needle
    for step in STEPS:
        source = (PIPELINE / f"{step}.py").read_text(encoding="utf-8")
        assert "bigquery" not in source
        if step == "rewrite":
            # The only steps that read Firestore, and only the settings document.
            assert "settings" in source
            for write in (".set(", ".update(", ".delete(", ".create(", ".add(", "batch(", "transaction("):
                assert write not in source, write
        else:
            assert "firestore" not in source


def test_deploy_script_parses_and_is_executable():
    assert SCRIPT.stat().st_mode & 0o111
    result = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert script_code().rstrip().endswith('main "$@"')


def test_entry_is_deployed_from_source_as_a_function_with_no_image():
    deploy = command(script_code(), 'gcloud run deploy "linkcast-entry-')
    assert "--source" in deploy and "--function" in deploy
    assert "--image" not in deploy
    assert not (PIPELINE / "entry" / "Dockerfile").exists()
    assert not list((PIPELINE / "entry").glob("*ockerfile*"))
    assert (PIPELINE / "entry" / "requirements.txt").exists()


def test_one_image_serves_every_step_and_is_deployed_with_the_limits():
    assert not (PIPELINE / "dockerfiles").exists()
    text = (PIPELINE / "Dockerfile").read_text(encoding="utf-8")
    assert 'linkcast.pipeline.${STEP:?STEP is not set}:create_app()' in text
    build = command(script_code(), "if gcloud builds submit")
    assert "linkcast-pipeline:${COMMIT}" in build and "_DOCKERFILE" not in build
    assert script_code().count("gcloud builds submit") == 1
    assert "src/linkcast/pipeline/Dockerfile" in (PIPELINE / "cloudbuild.yaml").read_text(encoding="utf-8")
    deploy = command(script_code(), 'gcloud run deploy "linkcast-step-')
    assert '--max-instances="$STEP_MAX_INSTANCES" --max="$STEP_MAX_INSTANCES"' in deploy
    assert '--concurrency="$STEP_CONCURRENCY"' in deploy
    assert '--image="${IMAGE_REPO}/linkcast-pipeline:${COMMIT}"' in deploy and "STEP=${step}@" in deploy
    assert "--no-allow-unauthenticated" in deploy
    assert "--allow-unauthenticated" not in deploy.replace("--no-allow-unauthenticated", "")
    # The entry is the only public service of the pipeline (#3).
    entry = command(script_code(), 'gcloud run deploy "linkcast-entry-')
    assert "--no-allow-unauthenticated" not in entry
    assert script_code().count("--allow-unauthenticated") == 1


def test_deploy_script_never_logs_in_and_asks_for_confirmation():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "revoke" not in text
    assert "gcloud auth login" not in text and "gcloud config" not in text
    assert 'read -r answer </dev/tty' in text and '"deploy"' in text
    code = script_code()
    assert code.index("step_terminal \"$@\"") < code.index("step_checkout \"$@\"")
    assert code.index("step_confirm") < code.index("read_setup\n")
    assert not re.search(r"\b(source|eval)\b[^\n]*(setup\.sh|\.env)", code)


def test_deploy_script_has_no_real_identifier(monkeypatch):
    # The Cloud Build bucket names are derived names of the same kind.
    monkeypatch.setattr(
        runbook,
        "BUCKET_FORMS",
        runbook.BUCKET_FORMS
        | {
            "${PROJECT_ID}_${REGION}_cloudbuild",
            "${PROJECT_NUMBER}-${REGION}-cloudbuild-logs",
            "run-sources-${PROJECT_ID}-${REGION}",
        },
    )
    assert runbook.identifier_problems(SCRIPT.read_text(encoding="utf-8")) == []


def test_config_files_have_the_pipeline_variables_and_no_identifiers():
    names = [
        "ENVIRONMENT", "MOCK_STEPS", "STEP_MAX_RETRIES", "STEP_TIMEOUT_SECONDS",
        "STEP_RETRY_WAIT_SECONDS", "STEP_MAX_INSTANCES", "STEP_CONCURRENCY",
        "DAILY_EPISODE_LIMIT", "TTS_VOICE", "REWRITE_MODEL", "FEED_TITLE", "DIGEST_MAX_ITEMS", "NOTION_VERSION",
        # The names of the secrets and of the service accounts (#179).
        "FEED_TOKEN_SECRET", "API_SECRET_NAME", "NOTION_TOKEN_SECRET",
        "FEED_SA", "STEP_SA", "WORKFLOW_SA", "ENTRY_SA", "DIGEST_SA",
    ]
    limits = {"dev": "50", "prod": "20"}  # decided by the maintainer on #14
    for env in ("dev", "prod"):
        text = (REPO_ROOT / "config" / f"{env}.env").read_text(encoding="utf-8")
        values = config_values(env)
        assert list(values) == names
        assert values["FEED_TITLE"] == {"dev": "LinkCast (dev)", "prod": "LinkCast"}[env]
        assert values["ENVIRONMENT"] == env
        assert values["REWRITE_MODEL"] == "gemini-3.8-flash"
        assert values["STEP_MAX_INSTANCES"] == "1"
        assert values["STEP_CONCURRENCY"] == {"dev": "8", "prod": "1"}[env]
        assert values["STEP_RETRY_WAIT_SECONDS"] == "5"
        assert values["DAILY_EPISODE_LIMIT"] == limits[env]
        assert runbook.identifier_problems(text) == []
    prod = (REPO_ROOT / "config" / "prod.env").read_text(encoding="utf-8")
    assert "agreed with the maintainer" in prod


def test_runbook_has_no_identifiers_and_known_variables_only():
    body = RUNBOOK.read_text(encoding="utf-8")
    assert runbook.identifier_problems(body) == []
    allowed = runbook.VARIABLES | runbook.READ_VALUES | {"ENTRY_URL", "EXECUTION", "API_SECRET", "OLD_SECRET", "COVER", "step", "IMAGE", "url"}
    for block in runbook.bash_blocks(body):
        assert not re.search(r"<[A-Z_]+>", block), block
        used = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", block))
        assert used <= allowed, used - allowed
    for needle in ("pipeline-deploy.sh dev", "mock_reject",
                   "mock_fail=rewrite:permanent", "mock_fail=audio:transient"):
        assert needle in body


def test_bigquery_schema_has_the_tracking_columns():
    import json

    schema = json.loads((PIPELINE / "step_runs.schema.json").read_text(encoding="utf-8"))
    assert [c["name"] for c in schema] == [
        "time", "environment", "execution", "link_id", "step", "event",
        "attempt", "input", "output", "error_kind", "error",
    ]


def test_workflow_expressions_have_no_single_quoted_literals():
    text = WORKFLOW.read_text(encoding="utf-8")
    for expression in re.findall(r"\$\{(.*?)\}(?=['\"]|$)", text, flags=re.MULTILINE):
        assert "'" not in expression, expression
    assert "fields['" not in text
    assert 'fields["updated"]' in text


def test_error_handler_reads_the_status_first_and_guards_the_body_type():
    # A structural check on the text (no YAML library is a dependency): each HTTP
    # branch of the classify switch first sets the reason from the status alone,
    # and reads e.body only inside a nested switch on get_type(e.body) == "map".
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "if(" not in text
    handler = text[text.index("- classify:") : text.index("- after_call:")]
    branches = re.split(r"^ {18}- condition: ", handler, flags=re.MULTILINE)[1:]
    assert len(branches) == 3
    assert branches[0].startswith("'${not(\"code\" in e)}'")
    assert "e.body" not in branches[0]
    for branch in branches[1:]:
        first_assign = branch.index("assign:")
        assert 'reason: \'${"HTTP " + string(e.code)}\'' in branch[first_assign:].split("switch:")[0]
        before_switch, nested = branch.split("switch:", 1)
        assert "e.body" not in before_switch
        assert nested.lstrip().startswith("- condition: '${get_type(e.body) == \"map\"}'")
        assert nested.count("e.body") == 2  # the condition and the read
        assert 'map.get(e.body, "error")' in nested
    assert branches[1].index("kind: transient") < branches[1].index("switch:")
    assert branches[2].index("kind: permanent") < branches[2].index("switch:")


def test_no_switch_branch_has_assign_beside_condition():
    # The documented form is a steps block; a bare assign next to a condition is
    # not confirmed. Lines of a condition entry: the dash line and the keys beside it.
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    for number, line in enumerate(lines):
        match = re.match(r"^( *)- condition: ", line)
        if not match:
            continue
        key_indent = " " * (len(match.group(1)) + 2)
        for following in lines[number + 1 :]:
            if not following.startswith(key_indent) or following.startswith(key_indent + "- "):
                break
            assert not following.startswith(key_indent + "assign:"), number + 1
    assert "response: {body: {}}" in "\n".join(lines)


def test_no_expression_holds_a_map_literal():
    """Workflows expressions accept list literals but not map literals."""
    text = WORKFLOW.read_text(encoding="utf-8")
    for expression in re.findall(r"\$\{.*?\}(?=['\"]|$)", text, flags=re.MULTILINE):
        assert "{" not in expression[2:], expression


def test_every_long_gcloud_call_is_preceded_by_a_progress_line():
    long_command = re.compile(
        r"\bgcloud (builds submit|run deploy|workflows deploy|services (enable|disable))\b"
    )
    lines = script_code().splitlines()
    found = 0
    for number, line in enumerate(lines):
        if long_command.search(line):
            found += 1
            assert any(
                previous.lstrip().startswith("progress ")
                for previous in lines[max(0, number - 6) : number]
            ), line
    assert found >= 6
    assert "Total time:" in script_code()


def test_no_connector_argument_name_has_a_dot():
    """A dotted argument such as updateMask.fieldPaths is rejected: pass it nested."""
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    calls = 0
    for number, line in enumerate(lines):
        if "call: googleapis." not in line:
            continue
        calls += 1
        indent = len(line) - len(line.lstrip())
        for following in lines[number + 1 :]:
            if following.strip() and len(following) - len(following.lstrip()) < indent:
                break
            assert not re.match(r"\s*[A-Za-z_]\w*\.[\w.]*:", following), following
    assert calls >= 4


def test_list_concat_appends_a_value_not_a_list_literal():
    """Workflows list.concat(list, value) appends one value: a list literal nests."""
    text = WORKFLOW.read_text(encoding="utf-8")
    calls = re.findall(r"list\.concat\(([^()]*)\)", text)
    assert calls
    for arguments in calls:
        assert "[" not in arguments, arguments


def test_usage_lists_the_parts_and_bad_parts_are_refused_before_any_gcloud_call():
    code = script_code()
    usage = re.search(r'^USAGE="(.*)"$', code, flags=re.MULTILINE)
    assert usage
    for part in ["workflow", "entry"] + [f"step:{step}" for step in STEPS]:
        assert part in usage.group(1), part
    parse = code.index("parse_parts()")
    body = code[parse : code.index("\n}\n", parse)]
    assert body.count('die "$USAGE"') >= 3
    # The parts are checked in step_terminal, before the pull and before any gcloud call.
    terminal = code[code.index("step_terminal() {") : code.index("step_confirm() {")]
    assert 'parse_parts "$@"' in terminal
    assert "gcloud" not in terminal.split('parse_parts "$@"')[0].replace("gcloud; do", "")
    main = code[code.index("main() {") :]
    assert main.index("step_terminal") < main.index("step_checkout")


def test_cloud_build_is_enabled_only_when_something_is_built():
    code = script_code()
    start = code.index("if (( NEED_BUILD_API )); then")
    assert code.index("gcloud services enable cloudbuild.googleapis.com") > start
    assert "NEED_BUILD_API=1" in code
    # The workflow and the entry function are deployed only when selected.
    assert "if (( DEPLOY_WORKFLOW )); then" in code
    assert "if (( DEPLOY_ENTRY )); then" in code


def test_cleanup_deletes_the_logs_bucket_and_the_run_sources_bucket():
    code = script_code()
    cleanup = code[code.index("cleanup() {") : code.index("on_exit() {")]
    number = code.index("gcloud projects describe")
    assert "value(projectNumber)" in code[number : number + 200]
    # The value is validated in a local variable before it reaches PROJECT_NUMBER.
    assert code.index("number =~ ^[0-9]+$") < code.index("PROJECT_NUMBER=$number")
    assert "PROJECT_NUMBER=$(" not in code
    assert "gs://${PROJECT_NUMBER}-${REGION}-cloudbuild-logs" in cleanup
    assert "gs://run-sources-${PROJECT_ID}-${REGION}" in cleanup
    assert "if (( DEPLOY_ENTRY || DEPLOY_DIGEST )); then" in cleanup
    guard = cleanup.index("if [[ $PROJECT_NUMBER =~ ^[0-9]+$ ]]; then")
    assert guard < cleanup.index("gs://${PROJECT_NUMBER}-${REGION}-cloudbuild-logs")
    assert "PROJECT_NUMBER:?" not in code
    confirm = code[code.index("step_confirm() {") : code.index("step_checkout() {")]
    assert "logs bucket" in confirm and "run-sources bucket" in confirm
    # A failed deletion is reported and never stops the cleanup.
    for message in ("the Cloud Build logs bucket", "the run-sources bucket"):
        assert f'say "cleanup: could not delete {message}"; CLEANUP_FAILED=1' in cleanup
    assert "run-sources" in cleanup.split("progress ", 1)[1].split("\n", 1)[0]


def test_entry_is_deployed_one_request_at_a_time_with_the_daily_limit():
    deploy = command(script_code(), 'gcloud run deploy "linkcast-entry-')
    assert "--max-instances=1 --max=1" in deploy
    assert "--concurrency=1" in deploy
    assert "ENVIRONMENT=${ENVIRONMENT}" in deploy
    assert "DAILY_EPISODE_LIMIT=${DAILY_EPISODE_LIMIT}" in deploy


def test_entry_is_public_and_reads_only_the_api_secret_of_its_environment():
    deploy = command(script_code(), 'gcloud run deploy "linkcast-entry-')
    assert "--allow-unauthenticated" in deploy
    assert '--set-secrets="API_SECRET=${API_SECRET_NAME}:latest"' in deploy
    for env in ("dev", "prod"):
        assert config_values(env)["API_SECRET_NAME"] == f"linkcast-api-secret-{env}"
    assert deploy.count("--set-secrets") == 1
    # The secret is never a plain variable, in the script or in the config files.
    assert "API_SECRET=" not in deploy.replace('--set-secrets="API_SECRET=', "")
    for name in ("dev", "prod"):
        # Only the name of the secret (API_SECRET_NAME) is there, never the token.
        assert not re.search(r"^API_SECRET=", (REPO_ROOT / "config" / f"{name}.env").read_text(encoding="utf-8"), flags=re.MULTILINE)


def test_deploy_script_requires_a_positive_daily_limit():
    code = script_code()
    read_config = code[code.index("read_config() {") : code.index("step_account() {")]
    assert "DAILY_EPISODE_LIMIT" in read_config.split("BASH_REMATCH")[0]
    assert "DAILY_EPISODE_LIMIT" in read_config[read_config.index("for required in") :]
    assert "^[1-9][0-9]*$" in read_config


def test_runbook_grants_the_entry_its_counter_and_checks_the_limit():
    body = RUNBOOK.read_text(encoding="utf-8")
    grants = [block for block in runbook.bash_blocks(body) if "${ENTRY_SA}@" in block]
    assert any('--role="roles/datastore.user"' in block for block in grants)
    assert "429" in body and "daily_limits" in body


def test_runbook_creates_grants_checks_and_revokes_the_api_secret():
    body = RUNBOOK.read_text(encoding="utf-8")
    blocks = "\n".join(runbook.bash_blocks(body))
    order = [
        'gcloud secrets create "$API_SECRET_NAME"',
        '--role="roles/secretmanager.secretAccessor"',
        '--member="allUsers" --role="roles/run.invoker"',
        'gcloud secrets versions access latest --secret="$API_SECRET_NAME"',
        "gcloud secrets versions disable",
        "./pipeline-deploy.sh prod entry",
    ]
    positions = [blocks.index(needle) for needle in order]
    assert positions == sorted(positions)
    # The accessor role is granted on the secret, not on the project, and the secret is not printed.
    grant = blocks[blocks.index("gcloud secrets add-iam-policy-binding") :].split("```")[0]
    assert "projects add-iam-policy-binding" not in grant.split("secretAccessor")[0]
    assert "echo $API_SECRET" not in blocks and 'echo "$API_SECRET' not in blocks
    assert "401" in body and "identity-token" not in body


def config_values(env: str) -> dict[str, str]:
    text = (REPO_ROOT / "config" / f"{env}.env").read_text(encoding="utf-8")
    values = dict(re.findall(r"^([A-Z_]+)=(.*)$", text, flags=re.MULTILINE))
    # One pair of quotes around a value is not part of it.
    return {name: re.sub(r'^"(.*)"$', r"\1", value) for name, value in values.items()}


def test_dev_config_runs_real_steps():
    values = config_values("dev")
    assert values["MOCK_STEPS"] == ""
    assert values["STEP_TIMEOUT_SECONDS"] == "540"
    assert values["TTS_VOICE"] == "it-IT-Chirp3-HD-Sadachbia"
    assert values["DAILY_EPISODE_LIMIT"] == "50"


def test_config_values_fit_the_deploy_regex():
    for env in ("dev", "prod"):
        for name, value in config_values(env).items():
            pattern = {
                "FEED_TITLE": r"[A-Za-z0-9 ()_-]+",
                "REWRITE_MODEL": r"[a-z0-9][a-z0-9.-]{0,63}",
                **{key: r"[a-z][a-z0-9-]{4,98}[a-z0-9]" for key in runbook.NAME_VARIABLES},
            }.get(name, r"[A-Za-z0-9,_-]*")
            assert re.fullmatch(pattern, value), (env, name)


def test_deploy_passes_the_real_step_variables():
    text = SCRIPT.read_text(encoding="utf-8")
    for needle in ("FEED_BUCKET=${FEED_BUCKET}",
                   "TTS_VOICE=${TTS_VOICE}", "REWRITE_MODEL=${REWRITE_MODEL}", "GOOGLE_CLOUD_PROJECT=${PROJECT_ID}", "--timeout=600"):
        assert needle in text, needle
    read_setup = text.split("read_setup() {")[1].split("read_config() {")[0]
    assert "BUCKET_NAME" in read_setup


def test_step_images_allow_long_requests():
    assert "--timeout 600" in (PIPELINE / "Dockerfile").read_text(encoding="utf-8")


def test_config_is_read_before_the_confirmation():
    main = SCRIPT.read_text(encoding="utf-8").split("main() {")[1]
    assert main.index("read_config") < main.index("step_confirm")


def test_files_are_written_as_raw_text():
    """A string body of objects.insert is stored JSON-encoded, with quotes."""
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "params: [bucket, name, content]" in text
    assert "body: '${text.encode(content)}'" in text
    assert "body: '${text}'" not in text


def test_step_concurrency_fits_the_threads_of_every_step_image():
    """A request beyond the gunicorn threads would wait inside the instance."""
    for env in ("dev", "prod"):
        text = (REPO_ROOT / "config" / f"{env}.env").read_text(encoding="utf-8")
        concurrency = int(re.search(r"^STEP_CONCURRENCY=(\d+)$", text, flags=re.MULTILINE).group(1))
        dockerfile = REPO_ROOT / "src" / "linkcast" / "pipeline" / "Dockerfile"
        threads = int(re.search(r"--threads (\d+)", dockerfile.read_text(encoding="utf-8")).group(1))
        assert concurrency <= threads, env


def test_deploy_uses_the_accounts_of_the_environment():
    code = script_code()
    for start, variable, account in (
        ('gcloud run deploy "linkcast-step-', "STEP_SA", "linkcast-step"),
        ('gcloud run deploy "linkcast-entry-', "ENTRY_SA", "linkcast-entry"),
        ('gcloud workflows deploy "linkcast-episode-', "WORKFLOW_SA", "linkcast-workflow"),
        ('gcloud run deploy "linkcast-digest-reader-', "DIGEST_SA", "linkcast-digest"),
    ):
        expected = f'--service-account="${{{variable}}}@${{PROJECT_ID}}.iam.gserviceaccount.com"'
        assert expected in command(code, start), account
        # The variable holds the account of the environment, as before.
        for env in ("dev", "prod"):
            assert config_values(env)[variable] == f"{account}-{env}", (env, variable)
    assert not re.search(r"linkcast-(step|entry|workflow)@", code)
    assert "FEED_PREFIX" not in code


STORAGE_ROLE = re.compile(r"roles/storage\.object(?:User|Viewer)")


def storage_grants(body: str) -> list[str]:
    """Every command of the runbook that grants a storage role on a bucket."""
    joined = "\n".join(runbook.bash_blocks(body))
    joined = re.sub(r"\\\n\s*", " ", joined)
    return [
        line for line in joined.splitlines()
        if "buckets add-iam-policy-binding" in line and STORAGE_ROLE.search(line)
    ]


def test_storage_grants_are_conditioned_on_the_folder_of_the_account():
    grants = storage_grants(RUNBOOK.read_text(encoding="utf-8"))
    assert grants
    for grant in grants:
        account = re.search(r"serviceAccount:\$\{(STEP|WORKFLOW|FEED)_SA\}@", grant)
        kind = account.group(1)
        env = re.search(r"/objects/(dev|prod)/", grant).group(1)
        if kind == "FEED":
            continue  # the next test: it also lists
        bucket = re.search(r'"gs://(\$[A-Z_]+)"', grant).group(1)
        # Exactly the folder of the account: no bucket branch, so no listing.
        expected = f"expression=resource.name.startsWith('projects/_/buckets/{bucket}/objects/{env}/')\""
        assert expected in grant, grant


def test_feed_account_may_list_the_bucket_but_read_only_its_folder():
    # The feed account is the one of setup.md; the pipeline runbook grants it nothing.
    assert not [
        grant for grant in storage_grants(RUNBOOK.read_text(encoding="utf-8")) if "${FEED_SA}" in grant
    ]
    grants = [
        grant for grant in storage_grants(runbook.RUNBOOK.read_text(encoding="utf-8"))
        if "${FEED_SA}" in grant
    ]
    assert len(grants) == 1
    assert "serviceAccount:${FEED_SA}@" in grants[0]
    assert "roles/storage.objectViewer" in grants[0]
    assert (
        "expression=resource.type == 'storage.googleapis.com/Bucket' || "
        "resource.name.startsWith('projects/_/buckets/$BUCKET_NAME/objects/dev/')\""
    ) in grants[0]


def section(body: str, heading: str) -> str:
    start = body.index(f"\n## {heading}")
    end = body.find("\n## ", start + 1)
    return body[start : end if end != -1 else len(body)]


EXCLUSION = 'resource.labels.service_name=("linkcast" OR "linkcast-feed-dev" OR "linkcast-feed-prod")'


def test_exclusion_matches_the_old_and_the_new_feed_services():
    setup = runbook.RUNBOOK.read_text(encoding="utf-8")
    step3 = setup[setup.index("## Step 3:") : setup.index("## Step 4:")]
    assert step3.count(EXCLUSION) == 2  # the filter and the line that prints it
    assert 'service_name="linkcast"\n' not in setup


def test_pipeline_bucket_lifecycle_and_soft_delete_are_documented():
    body = RUNBOOK.read_text(encoding="utf-8")
    bucket = section(body, "Pipeline 2: Bucket")
    assert '"age": 30' in bucket and "--lifecycle-file" in bucket
    assert "2026-12-08" in bucket and "Soft Delete" in bucket


def test_old_names_are_gone():
    """The names of before the environments (the migration is complete) appear nowhere."""
    old = re.compile(r"test/|FEED_PREFIX|linkcast-run|linkcast-(?:entry|workflow|step)(?![-\w])")
    paths = [
        "infra/setup.md", "gcp.example.env", "infra/pipeline.md", "docs/gcp-project.md",
        "docs/core-workflow.md", "README.md", "CLAUDE.md", "config/dev.env", "config/prod.env",
        "gcp-deploy.sh", "pipeline-deploy.sh",
    ]
    for name in paths:
        body = (REPO_ROOT / name).read_text(encoding="utf-8")
        # "pytest tests/" and "tests/app" are the test folder, not the old bucket folder.
        body = re.sub(r"\btests/", "", body)
        assert not old.search(body), (name, old.search(body))
    for path in [
        *(REPO_ROOT / "src").rglob("*.py"),
        *(REPO_ROOT / "src").rglob("*Dockerfile"),
        *(REPO_ROOT / "docs" / "diagrams").glob("*.svg"),
    ]:
        assert not old.search(path.read_text(encoding="utf-8")), path


def test_deploy_script_accepts_the_title_line_of_the_config_files():
    """The pipeline does not use FEED_TITLE, but must not refuse the file that holds it."""
    code = script_code()
    read_config = code[code.index("read_config() {") : code.index("step_account() {")]
    accepted = "FEED_TITLE) [[ $value =~ ^[A-Za-z0-9\\ ()_-]+$ ]] || die"
    assert read_config.index(accepted) < read_config.index('*) die "line $number of $file sets $name')
    for env in ("dev", "prod"):
        assert re.fullmatch(r"[A-Za-z0-9 ()_-]+", config_values(env)["FEED_TITLE"])


# --- the digest reader (#151) ------------------------------------------------------


def parse_parts_body() -> str:
    code = script_code()
    parse = code.index("parse_parts() {")
    return code[parse : code.index("\n}\n", parse)]


def test_digest_reader_is_a_part_on_request_only():
    code = script_code()
    usage = re.search(r'^USAGE="(.*)"$', code, flags=re.MULTILINE).group(1)
    assert "[digest-reader]" in usage
    body = parse_parts_body()
    default = body[body.index("if (( $# == 0 )); then") : body.index("fi", body.index("if (( $# == 0 )); then"))]
    assert "DEPLOY_DIGEST" not in default
    assert "digest-reader)" in body and "DEPLOY_DIGEST=1" in body
    assert "if (( count > 0 || DEPLOY_ENTRY || DEPLOY_DIGEST )); then" in body


def test_digest_reader_is_refused_in_prod_before_any_gcloud_call():
    body = parse_parts_body()
    part = body[body.index("digest-reader)") : body.index(";;", body.index("digest-reader)"))]
    assert '[[ $env == "dev" ]] || die' in part
    assert "until the prod values are agreed" in part
    assert "gcloud" not in body


def test_digest_reader_is_private_with_its_account_and_secret():
    deploy = command(script_code(), 'gcloud run deploy "linkcast-digest-reader-')
    assert '--source "$SRC/src/linkcast/pipeline/digest_reader" --function digest_reader' in deploy
    assert "--image" not in deploy
    assert "--no-allow-unauthenticated" in deploy and "--allow-unauthenticated" not in deploy.replace("--no-allow", "")
    assert '--service-account="${DIGEST_SA}@${PROJECT_ID}.iam.gserviceaccount.com"' in deploy
    assert deploy.count("--set-secrets") == 1
    assert '--set-secrets="NOTION_TOKEN=${NOTION_TOKEN_SECRET}:latest"' in deploy
    for env in ("dev", "prod"):
        assert config_values(env)["NOTION_TOKEN_SECRET"] == f"linkcast-notion-token-{env}"
    assert "--max-instances=1 --max=1" in deploy and "--concurrency=1" in deploy
    env_vars = re.search(r'--set-env-vars="\^@\^([^"]*)"', deploy).group(1).split("@")
    assert [v.split("=", 1)[0] for v in env_vars] == [
        "WORKFLOW", "ENVIRONMENT", "DIGEST_MAX_ITEMS", "NOTION_VERSION",
        "DIGEST_PARENT_PAGE_ID", "DIGEST_TITLE_PREFIX",
    ]
    assert "workflows/linkcast-episode-${ENVIRONMENT}" in env_vars[0]
    assert not (PIPELINE / "digest_reader" / "Dockerfile").exists()
    requirements = (PIPELINE / "digest_reader" / "requirements.txt").read_text(encoding="utf-8")
    for name in ("functions-framework", "google-cloud-workflows", "google-cloud-firestore", "httpx", "tzdata"):
        assert name in requirements


def test_scheduler_job_runs_daily_at_0830_rome_with_oidc_and_no_retries():
    code = script_code()
    job = command(code, 'gcloud scheduler jobs "$action" http "linkcast-digest-reader-')
    for expected in (
        '--schedule="30 8 * * *"',
        '--time-zone="Europe/Rome"',
        '--uri="$url"',
        "--http-method=POST",
        '--oidc-service-account-email="${DIGEST_SA}@${PROJECT_ID}.iam.gserviceaccount.com"',
        '--oidc-token-audience="$url"',
        "--max-retry-attempts=0",
    ):
        assert expected in job, expected
    describe = code.index('gcloud scheduler jobs describe "linkcast-digest-reader-')
    assert code.index("action=create") < describe < code.index("action=update")
    checks = code[code.index("step_checks() {") : code.index("step_result() {")]
    assert "gcloud scheduler jobs describe" in checks and "ENABLED" in checks


def test_digest_values_come_from_setup_only_when_the_part_is_deployed():
    code = script_code()
    read_setup = code[code.index("read_setup() {") : code.index("read_config() {")]
    assert "DIGEST_PARENT_PAGE_ID)" in read_setup and "DIGEST_TITLE_PREFIX)" in read_setup
    assert "^[0-9a-f]{32}$" in read_setup
    assert "*@*" in read_setup
    tail = read_setup[read_setup.index("if (( DEPLOY_DIGEST )); then") :]
    assert "DIGEST_PARENT_PAGE_ID is missing" in tail and "DIGEST_TITLE_PREFIX is missing" in tail


def test_deploy_script_requires_the_digest_settings_of_the_config():
    code = script_code()
    read_config = code[code.index("read_config() {") : code.index("step_account() {")]
    for name in ("DIGEST_MAX_ITEMS", "NOTION_VERSION"):
        assert name in read_config.split("parse_assignment")[1].split("esac")[0]
        assert name in read_config[read_config.index("for required in") :]
    assert '[[ $DIGEST_MAX_ITEMS =~ ^[1-9][0-9]*$ ]]' in read_config


def test_cleanup_deletes_run_sources_after_the_digest_deploy_too():
    code = script_code()
    cleanup = code[code.index("cleanup() {") : code.index("on_exit() {")]
    assert "if (( DEPLOY_ENTRY || DEPLOY_DIGEST )); then" in cleanup
    confirm = code[code.index("step_confirm() {") : code.index("step_checkout() {")]
    assert "the digest reader function and its daily scheduler job" in confirm


def test_digest_cap_is_higher_in_dev_than_in_prod():
    assert config_values("dev")["DIGEST_MAX_ITEMS"] == "20"
    assert config_values("prod")["DIGEST_MAX_ITEMS"] == "5"
    assert config_values("dev")["NOTION_VERSION"] == config_values("prod")["NOTION_VERSION"] == "2022-06-28"


def test_prod_mocks_the_five_steps():
    assert config_values("prod")["MOCK_STEPS"] == "extraction,rewrite,audio,mp3,feed"


def test_workflow_calls_the_five_steps_in_order_and_each_output_is_the_next_input():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "step_list: [extraction, rewrite, audio, mp3, feed]" in text
    assert "abstract" not in text and "brief_empty" not in text
    check = text[text.index("- check_step:") : text.index("- step_failed:")]
    assert "pass_output" in check and "next: continue" in check


def test_deploy_script_reads_the_model_with_dots_and_hands_it_to_the_workflow():
    code = script_code()
    assert "REWRITE_MODEL) [[ $value =~ ^[a-z0-9][a-z0-9.-]{0,63}$ ]]" in code
    assert "ABSTRACT" not in code and "abstract" not in code
    assert "STEP_URL_AUDIO=${STEP_URL_AUDIO},STEP_URL_MP3=${STEP_URL_MP3}" in code
    assert "step:audio|step:mp3|step:feed" in code


def test_runbook_step_loops_name_every_step():
    """Each ``for step in ...`` loop of the runbook lists all the steps, in order."""
    loops = re.findall(r"for step in ([a-z0-9 ]+); do", RUNBOOK.read_text(encoding="utf-8"))
    assert len(loops) >= 2
    for loop in loops:
        assert loop.split() == STEPS, loop


def test_every_service_has_its_live_maxima_checked_at_both_levels():
    # #174: the revision maximum (--max-instances) and the service maximum
    # (--max) are read back after the deploy, for the steps, the entry and the
    # digest reader.
    code_text = script_code()
    helper = code_text.split("check_live_maxima() {", 1)[1].split("\n}\n", 1)[0]
    assert 'autoscaling.knative.dev/maxScale' in helper
    assert 'metadata.annotations."run.googleapis.com/maxScale"' in helper
    assert '[[ $revision_max == "$want" ]]' in helper
    assert '[[ $service_max == "$want" ]]' in helper
    assert 'check_live_maxima "linkcast-step-${step}-${ENVIRONMENT}" "$STEP_MAX_INSTANCES"' in code_text
    assert 'check_live_maxima "linkcast-entry-${ENVIRONMENT}" 1' in code_text
    assert 'check_live_maxima "linkcast-digest-reader-${ENVIRONMENT}" 1' in code_text


def runbook_headings(body: str) -> list[str]:
    return re.findall(r"^## (.+)$", body, flags=re.MULTILINE)


def test_runbook_sections_are_numbered_with_no_gap_and_in_the_order_of_a_new_project():
    body = RUNBOOK.read_text(encoding="utf-8")
    headings = runbook_headings(body)
    numbered = [h for h in headings if h.startswith("Pipeline ") and h[9].isdigit()]
    assert [int(re.match(r"Pipeline (\d+):", h).group(1)) for h in numbered] == list(
        range(1, len(numbered) + 1)
    )
    names = [h.split(": ", 1)[1] for h in numbered]
    order = [
        "Enable the APIs",
        "Bucket",
        "BigQuery dataset and table",
        "Service accounts and grants",
        "The API secret (#3)",
        "Deploy the environment",
        "Let the workflow call the steps",
        "Checks of the real steps",
        "Checks with mock steps",
    ]
    assert names[: len(order)] == order
    assert headings[-1] == "Pipeline teardown"
    assert "Migration" not in body and "migration" not in body


def test_apis_and_grants_of_the_real_steps_come_before_the_deploy():
    body = RUNBOOK.read_text(encoding="utf-8")
    deploy = body.index("## Pipeline 6: Deploy the environment")
    before = body[:deploy]
    for needle in (
        "texttospeech.googleapis.com",
        "aiplatform.googleapis.com",
        "secretmanager.googleapis.com",
        '--role="roles/aiplatform.user"',
        '--role="roles/datastore.viewer"',
        'gcloud storage buckets add-iam-policy-binding "gs://$BUCKET_NAME"',
        'gcloud secrets create "$API_SECRET_NAME"',
    ):
        assert needle in before, needle
    # The invoker grants need the services, so they come after the deploy.
    assert body.index('--role="roles/run.invoker"') > deploy


def test_cloud_translation_is_not_set_up_and_only_a_removal_note_remains():
    body = RUNBOOK.read_text(encoding="utf-8")
    assert "services enable translate" not in body
    assert "translate.googleapis.com" in body  # in the removal note
    assert body.count("roles/cloudtranslate.user") == 1
    removal = section(body, "Pipeline 4: Service accounts and grants")
    assert removal.index("### Cloud Translation (optional removal)") < removal.index("cloudtranslate.user")
    teardown = section(body, "Pipeline teardown")
    assert "cloudtranslate" not in teardown and "translate.googleapis.com" not in teardown


def test_teardown_removes_every_project_role_the_runbook_grants():
    body = RUNBOOK.read_text(encoding="utf-8")
    setup = section(body, "Pipeline 4: Service accounts and grants").split("### Cloud Translation")[0]
    granted = set(
        re.findall(
            r'projects add-iam-policy-binding[^`]*?\$\{(\w+_SA)\}[^`]*?--role="(roles/[\w.]+)"',
            setup,
        )
    )
    assert len(granted) >= 5
    teardown = section(body, "Pipeline teardown")
    removed = set(
        re.findall(
            r'projects remove-iam-policy-binding[^\n]*?\$\{(\w+_SA)\}[^\n]*?--role=(roles/[\w.]+)',
            teardown,
        )
    )
    assert granted <= removed, granted - removed
    # The feed bucket is not deleted by the teardown: its grant is removed.
    assert "buckets remove-iam-policy-binding \"gs://$BUCKET_NAME\"" in teardown


def test_checks_of_the_real_steps_come_first_and_mention_the_transcripts():
    body = RUNBOOK.read_text(encoding="utf-8")
    real = section(body, "Pipeline 8: Checks of the real steps")
    assert ".vtt" in real and "transcript" in real
    assert body.index("Pipeline 8: Checks of the real steps") < body.index("Pipeline 9: Checks with mock steps")


def test_checks_with_mock_steps_say_so_and_are_written_for_prod():
    body = RUNBOOK.read_text(encoding="utf-8")
    mock = section(body, "Pipeline 9: Checks with mock steps")
    assert "all in `MOCK_STEPS`" in mock and "`prod`" in mock
    assert "source config/prod.env" in mock
    assert "linkcast-entry-prod" in mock and "linkcast-step-$step-prod" in mock
    assert "daily_limits/prod-<today>" in mock
    assert "-dev" not in mock and "config/dev.env" not in mock
    # The limit of the check is the one of config/prod.env.
    limit = re.search(r"^DAILY_EPISODE_LIMIT=(\d+)$", (REPO_ROOT / "config" / "prod.env").read_text(), re.M)
    assert f"`{limit.group(1)}` in `config/prod.env`" in mock
    assert f"seq 1 {int(limit.group(1)) + 1}" in mock
    # The counter is reset with the control tool, not "never by hand".
    assert "linkcast-ctl.sh reset limits --env prod" in mock
    assert "never reset by hand" not in body


def test_the_test_articles_of_191_are_a_section_of_their_own():
    body = RUNBOOK.read_text(encoding="utf-8")
    articles = section(body, "Pipeline 10: The spoken text as a brief and a body (#191)")
    assert "huggingface.co/papers/2611.28947" in articles
    assert "sections.json" in articles

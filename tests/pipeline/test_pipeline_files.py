"""Checks on the text of the workflow, the deploy script and the runbook of the pipeline.

They read files, run ``bash -n`` and run only some functions of the deploy script (the
arguments, the checks of the checkout, the confirmation and the exit): a session never
runs the whole script.
"""

import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "src" / "linkcast" / "pipeline"
WORKFLOW = PIPELINE / "workflow.yaml"
SCRIPT = REPO_ROOT / "pipeline-deploy.sh"
READER = REPO_ROOT / "scripts" / "read-env.sh"
RUNBOOK = REPO_ROOT / "infra" / "pipeline.md"
STEPS = ["extraction", "rewrite", "audio", "mp3", "feed"]

sys.path.insert(0, str(REPO_ROOT / "tests"))
import test_gcp_deploy as gcp_deploy  # noqa: E402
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


def test_entry_is_deployed_from_its_own_image_with_no_automatic_base_image():
    build = command(script_code(), 'build_image "_IMAGE=${IMAGE_REPO}/linkcast-entry:')
    assert "linkcast-entry:${COMMIT}" in build and "src/linkcast/pipeline/entry/cloudbuild.yaml" in build
    assert "src/linkcast/pipeline/entry/Dockerfile" in (PIPELINE / "entry" / "cloudbuild.yaml").read_text(encoding="utf-8")
    assert "uv sync --frozen --only-group entry" in (PIPELINE / "entry" / "Dockerfile").read_text(encoding="utf-8")
    assert not (PIPELINE / "entry" / "requirements.txt").exists()
    deploy = command(script_code(), 'gcloud run deploy "linkcast-entry-')
    assert '--image="${IMAGE_REPO}/linkcast-entry:${COMMIT}" --clear-base-image' in deploy
    for option in ("--source", "--function", "--base-image ", "--build-service-account"):
        assert option not in deploy, option
    assert 'check_no_base_image "linkcast-entry-${ENVIRONMENT}"' in function("step_deploy")


BASE_IMAGE_STUB = """
die() { printf '%s\\n' "$*" >&2; exit 1; }
gcloud() {
  case "$*" in
    *runtimeClassName*) printf '%s' "$RUNTIME" ;;
    *base-images*) printf '%s' "$IMAGES" ;;
  esac
  return "$STATUS"
}
REGION=europe-west1 PROJECT_ID=p
"""


@pytest.mark.parametrize("runtime, images, status, ok", [
    ("", "", "0", True),
    ("run.googleapis.com/linux-base-image-update", "", "0", False),
    ("", '{"":"python313"}', "0", False),
    ("", "", "1", False),
])
def test_the_deploy_reads_back_the_base_image_settings(runtime, images, status, ok):
    program = BASE_IMAGE_STUB + function("check_no_base_image") + "\n}\ncheck_no_base_image linkcast-entry-dev\n"
    env = {"RUNTIME": runtime, "IMAGES": images, "STATUS": status, "PATH": "/usr/bin:/bin"}
    result = subprocess.run(["bash", "-c", program], capture_output=True, text=True, env=env)
    assert (result.returncode == 0) == ok, result.stderr


def test_one_image_serves_every_step_and_is_deployed_with_the_limits():
    assert not (PIPELINE / "dockerfiles").exists()
    text = (PIPELINE / "Dockerfile").read_text(encoding="utf-8")
    assert 'linkcast.pipeline.${STEP:?STEP is not set}:create_app()' in text
    build = command(script_code(), "build_image \"_IMAGE=${IMAGE_REPO}/linkcast-pipeline:")
    assert "linkcast-pipeline:${COMMIT}" in build and "_DOCKERFILE" not in script_code()
    assert script_code().count("gcloud builds submit") == 1
    assert "src/linkcast/pipeline/Dockerfile" in (PIPELINE / "cloudbuild.yaml").read_text(encoding="utf-8")
    deploy = command(script_code(), 'gcloud run deploy "linkcast-step-')
    assert '--max-instances="$STEP_MAX_INSTANCES" --max="$STEP_MAX_INSTANCES"' in deploy
    assert '--concurrency="$STEP_CONCURRENCY"' in deploy
    assert '--image="${IMAGE_REPO}/linkcast-pipeline:${COMMIT}"' in deploy and "STEP=${step}@" in deploy
    # The step services are private; agents' mode sets no invoker policy (#233).
    assert "${INVOKER_ARGS[@]" in deploy and "--allow-unauthenticated" not in deploy
    assert 'INVOKER_ARGS=("--no-allow-unauthenticated")' in script_code()
    # The entry is the only public service of the pipeline (#3).
    entry = command(script_code(), 'gcloud run deploy "linkcast-entry-')
    assert "--no-allow-unauthenticated" not in entry
    assert script_code().count('("--allow-unauthenticated")') == 1


def test_deploy_script_never_logs_in_and_asks_for_confirmation():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "revoke" not in text
    assert "gcloud auth login" not in text
    assert "gcloud config set" not in text and "gcloud config unset" not in text
    assert 'read -r answer </dev/tty' in text and '"deploy"' in text
    code = script_code()
    assert code.index("step_terminal \"$@\"") < code.index("step_checkout \"$@\"")
    assert code.index("step_confirm") < code.index("read_setup\n")
    assert not re.search(r"\b(source|eval)\b[^\n]*(setup\.sh|\.env)", code)


def test_deploy_script_refuses_adc_only_in_the_default_configuration():
    code = script_code()
    assert '"$HOME/.config/gcloud/application_default_credentials.json"' in code
    assert "CLOUDSDK_CONFIG" not in code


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
    # The domain of IAP's own service account is no project id.
    monkeypatch.setattr(runbook, "PROJECT_FORMS", runbook.PROJECT_FORMS | {"gcp-sa-iap"})
    assert runbook.identifier_problems(SCRIPT.read_text(encoding="utf-8")) == []


def test_config_files_have_the_pipeline_variables_and_no_identifiers():
    names = [
        "ENVIRONMENT", "MOCK_STEPS", "STEP_MAX_RETRIES", "STEP_TIMEOUT_SECONDS",
        "STEP_RETRY_WAIT_SECONDS", "STEP_MAX_INSTANCES", "STEP_CONCURRENCY",
        "DAILY_EPISODE_LIMIT", "TTS_VOICE", "REWRITE_MODEL", "FEED_TITLE", "DIGEST_MAX_ITEMS",
        # The names of the secrets and of the service accounts (#179).
        "FEED_TOKEN_SECRET", "API_SECRET_NAME",
        "FEED_SA", "STEP_SA", "WORKFLOW_SA", "ENTRY_SA", "UI_SA", "UI_API_SA",
    ]
    limits = {"dev": "50", "prod": "10"}  # decided by the maintainer on #14 and #288
    for env in ("dev", "prod"):
        text = (REPO_ROOT / "config" / env / "app.env").read_text(encoding="utf-8")
        values = config_values(env)
        # Only dev has the account of the worker sessions (#233).
        assert list(values) == names + (["AGENT_SA"] if env == "dev" else [])
        assert values["FEED_TITLE"] == {"dev": "LinkCast (dev)", "prod": "LinkCast Pro"}[env]
        assert values["ENVIRONMENT"] == env
        assert values["REWRITE_MODEL"] == "gemini-3.1-flash-lite"
        assert values["STEP_MAX_INSTANCES"] == "1"
        assert values["STEP_CONCURRENCY"] == {"dev": "8", "prod": "5"}[env]
        assert values["STEP_RETRY_WAIT_SECONDS"] == "5"
        assert values["DAILY_EPISODE_LIMIT"] == limits[env]
        assert values["STEP_TIMEOUT_SECONDS"] == "540"
        assert runbook.identifier_problems(text) == []


def test_runbook_has_no_identifiers_and_known_variables_only():
    body = RUNBOOK.read_text(encoding="utf-8")
    assert runbook.identifier_problems(body) == []
    allowed = runbook.VARIABLES | runbook.READ_VALUES | {"ENTRY_URL", "EXECUTION", "API_SECRET", "OLD_SECRET", "COVER", "step", "IMAGE", "url"}
    for block in runbook.bash_blocks(body):
        assert not re.search(r"<[A-Z_]+>", block), block
        used = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", block))
        assert used <= allowed, used - allowed
    assert "pipeline-deploy.sh --env dev" in body and "prod-deploy.md" in body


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


def test_error_handler_reads_the_status_first_and_the_body_once():
    # A structural check on the text (no YAML library is a dependency): the classify
    # switch sets kind and reason from the status alone; the body is read once, in
    # the step after it, only when there is a code and only if e.body is a map.
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "if(" not in text
    handler = text[text.index("- classify:") : text.index("- after_call:")]
    classify, read_body = handler.split("- read_body:")
    assert "e.body" not in classify
    assert len(re.findall(r"^ {18}- condition: ", classify, flags=re.MULTILINE)) == 3
    assert read_body.count("e.body") == 2  # the condition and the read
    assert read_body.lstrip().startswith("switch:")
    assert "- condition: '${\"code\" in e}'" in read_body
    assert read_body.index('"code" in e') < read_body.index("get_type(e.body)")
    assert 'map.get(e.body, "error")' in read_body


def test_step_request_has_no_params():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "params: {}" not in text
    assert "body: {link_id: '${link_id}', input: '${input}', attempt: '${attempt}'}" in text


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
    assert 'parse_args "$@"' in terminal
    assert 'parse_parts "$@"' in function("parse_args")
    assert "gcloud" not in terminal.split('parse_args "$@"')[0].replace("gcloud; do", "")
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


def test_cleanup_deletes_the_logs_bucket_but_never_the_run_sources_bucket():
    code = script_code()
    cleanup = code[code.index("cleanup() {") : code.index("on_exit() {")]
    number = code.index("gcloud projects describe")
    assert "value(projectNumber)" in code[number : number + 200]
    # The value is validated in a local variable before it reaches PROJECT_NUMBER.
    assert code.index("number =~ ^[0-9]+$") < code.index("PROJECT_NUMBER=$number")
    assert "PROJECT_NUMBER=$(" not in code
    assert "gs://${PROJECT_NUMBER}-${REGION}-cloudbuild-logs" in cleanup
    guard = cleanup.index("if [[ $PROJECT_NUMBER =~ ^[0-9]+$ ]]; then")
    assert guard < cleanup.index("gs://${PROJECT_NUMBER}-${REGION}-cloudbuild-logs")
    assert "PROJECT_NUMBER:?" not in code
    confirm = code[code.index("step_confirm() {") : code.index("step_checkout() {")]
    assert "logs bucket" in confirm
    # The run-sources bucket and the Cloud Build API stay (#233).
    assert "run-sources" not in cleanup and "run-sources" not in confirm
    assert "gcloud services disable" not in code
    assert "BUILD_ENABLED_BY_RUN" not in code and "APIS_BEFORE" not in code
    # A failed deletion is reported and never stops the cleanup.
    assert 'say "cleanup: could not delete the Cloud Build logs bucket"; CLEANUP_FAILED=1' in cleanup


def test_entry_is_deployed_one_request_at_a_time_with_the_daily_limit():
    deploy = command(script_code(), 'gcloud run deploy "linkcast-entry-')
    assert "--max-instances=1 --max=1" in deploy
    assert "--concurrency=1" in deploy
    assert "ENVIRONMENT=${ENVIRONMENT}" in deploy
    assert "DAILY_EPISODE_LIMIT=${DAILY_EPISODE_LIMIT}" in deploy
    assert "DIGEST_MAX_ITEMS=${DIGEST_MAX_ITEMS}" in deploy  # the most links of one MCP call (#200)


def test_entry_is_public_and_receives_no_secret():
    deploy = command(script_code(), 'gcloud run deploy "linkcast-entry-')
    assert "${entry_invoker_args[@]" in deploy
    assert 'entry_invoker_args=("--allow-unauthenticated")' in script_code()
    # #260: the entry checks the hash in Firestore, and the secret of an earlier
    # revision is removed.
    assert "--clear-secrets" in deploy and "--set-secrets" not in deploy
    for env in ("dev", "prod"):
        assert config_values(env)["API_SECRET_NAME"] == f"linkcast-api-secret-{env}"
    # #262: no service receives a secret any more.
    code = script_code()
    assert "--set-secrets" not in code and "API_SECRET=" not in code
    for name in ("dev", "prod"):
        # Only the name of the secret (API_SECRET_NAME) is there, never the token.
        assert not re.search(r"^API_SECRET=", (REPO_ROOT / "config" / name / "app.env").read_text(encoding="utf-8"), flags=re.MULTILINE)


def test_deploy_script_requires_a_positive_daily_limit():
    code = script_code()
    read_config = code[code.index("read_config() {") : code.index("step_account() {")]
    assert "DAILY_EPISODE_LIMIT" in read_config[read_config.index("require_vars") :]
    assert "DAILY_EPISODE_LIMIT | DIGEST_MAX_ITEMS) pattern='^[1-9][0-9]*$'" in READER.read_text(encoding="utf-8")


def config_values(env: str) -> dict[str, str]:
    text = (REPO_ROOT / "config" / env / "app.env").read_text(encoding="utf-8")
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
        text = (REPO_ROOT / "config" / env / "app.env").read_text(encoding="utf-8")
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


EXCLUSION = 'resource.labels.service_name=("linkcast" OR "linkcast-feed-dev" OR "linkcast-feed-prod")'


def test_exclusion_matches_the_old_and_the_new_feed_services():
    setup = runbook.RUNBOOK.read_text(encoding="utf-8")
    step3 = setup[setup.index("## Step 3:") : setup.index("## Step 4:")]
    assert step3.count(EXCLUSION) == 2  # the filter and the line that prints it
    assert 'service_name="linkcast"\n' not in setup


def test_a_second_exclusion_covers_the_addresses_sent_to_the_web_page():
    setup = runbook.RUNBOOK.read_text(encoding="utf-8")
    step3 = setup[setup.index("## Step 3:") : setup.index("## Step 4:")]
    for line in ('resource.labels.service_name="linkcast-ui-dev"', 'httpRequest.requestUrl=~"url(=|%3D)"'):
        assert step3.count(line) == 2  # the filter and the line that prints it
    removal = setup[setup.index("Then in the console: delete the Logging exclusion") :]
    assert "`linkcast-ui-address`" in step3 and "`linkcast-ui-address`" in removal


def test_deploy_script_accepts_the_title_line_of_the_config_files():
    """The pipeline does not use FEED_TITLE, but the shared reader must not refuse the file that holds it."""
    assert "FEED_TITLE) pattern='^[A-Za-z0-9 ()_-]+$'" in READER.read_text(encoding="utf-8")
    for env in ("dev", "prod"):
        assert re.fullmatch(r"[A-Za-z0-9 ()_-]+", config_values(env)["FEED_TITLE"])


def parse_parts_body() -> str:
    code = script_code()
    parse = code.index("parse_parts() {")
    return code[parse : code.index("\n}\n", parse)]


@pytest.mark.parametrize("env", ["dev", "prod"])
@pytest.mark.parametrize("agents", [0, 1])
def test_the_removed_digest_reader_is_an_unknown_part_before_any_gcloud_call(env, agents):
    """#252: no case of its own, so it gets the usage, and nothing else runs."""
    code = script_code()
    usage = re.search(r'^USAGE="(.*)"$', code, flags=re.MULTILINE).group(1)
    program = "\n".join([
        'die() { printf "%s\\n" "$*" >&2; exit 1; }',
        "gcloud() { echo called-gcloud; }",
        f'USAGE="{usage}"',
        f"AGENTS={agents}",
        parse_parts_body() + "\n}",
        "parse_parts digest-reader",
        "echo accepted",
    ])
    result = subprocess.run(["bash", "-c", program], capture_output=True, text=True, check=False)
    assert result.returncode == 1
    assert result.stderr == usage + "\n" and result.stdout == ""
    assert "digest" not in usage


def test_digest_max_items_is_the_cap_of_one_mcp_call_and_is_required():
    assert config_values("dev")["DIGEST_MAX_ITEMS"] == "20"
    assert config_values("prod")["DIGEST_MAX_ITEMS"] == "5"
    code = script_code()
    read_config = code[code.index("read_config() {") : code.index("step_account() {")]
    assert "DIGEST_MAX_ITEMS" in read_config[read_config.index("require_vars") :]


def test_prod_runs_the_real_steps():
    assert config_values("prod")["MOCK_STEPS"] == ""


def test_workflow_calls_the_five_steps_in_order_and_each_output_is_the_next_input():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "step_list: [extraction, rewrite, audio, mp3, feed]" in text
    assert "abstract" not in text and "brief_empty" not in text
    check = text[text.index("- check_step:") : text.index("- step_failed:")]
    assert "pass_output" in check and "next: continue" in check


def test_deploy_script_reads_the_model_with_dots_and_hands_it_to_the_workflow():
    code = script_code()
    assert "REWRITE_MODEL) pattern='^[a-z0-9][a-z0-9.-]{0,63}$'" in READER.read_text(encoding="utf-8")
    assert "ABSTRACT" not in code and "abstract" not in code
    assert "STEP_URL_AUDIO=${STEP_URL_AUDIO},STEP_URL_MP3=${STEP_URL_MP3}" in code
    assert "step:audio|step:mp3|step:feed" in code


def test_every_service_has_its_live_maxima_checked_at_both_levels():
    # #174: the revision maximum (--max-instances) and the service maximum
    # (--max) are read back after the deploy, for the steps and the entry.
    code_text = script_code()
    helper = code_text.split("check_live_maxima() {", 1)[1].split("\n}\n", 1)[0]
    assert 'autoscaling.knative.dev/maxScale' in helper
    assert 'metadata.annotations."run.googleapis.com/maxScale"' in helper
    assert '[[ $revision_max == "$want" ]]' in helper
    assert '[[ $service_max == "$want" ]]' in helper
    assert 'check_live_maxima "linkcast-step-${step}-${ENVIRONMENT}" "$STEP_MAX_INSTANCES"' in code_text
    assert 'check_live_maxima "linkcast-entry-${ENVIRONMENT}" 1' in code_text


# ------------------------------------------------ agents' mode (#233)


def function(name: str) -> str:
    code = script_code()
    start = code.index(f"{name}() {{")
    return code[start : code.index("\n}\n", start)]


def test_agents_mode_is_chosen_by_the_role_and_asks_nothing_on_a_terminal():
    terminal = function("step_terminal")
    assert re.search(r'if \[\[ -n \$\{AGENT_ROLE:-\} \]\]; then\s+AGENTS=1', terminal)
    # Without a role, a Claude Code shell or a preset login is still refused.
    assert "CLAUDECODE" in terminal and "AGENT_GH_LOGIN" in terminal
    assert terminal.index("AGENTS=1") < terminal.index("/dev/tty")
    assert "if (( ! AGENTS )); then" in terminal
    assert 'parse_args "$@"' in terminal
    assert '[[ $ENVIRONMENT == "dev" ]] || die "agents\' mode deploys dev only"' in function("parse_args")
    confirm = function("step_confirm")
    assert confirm.index("if (( AGENTS )); then") < confirm.index("/dev/tty")
    assert "return 0" in confirm.split("/dev/tty")[0]


def test_agents_mode_needs_the_impersonation_before_anything_runs():
    account = function("step_account")
    assert "gcloud config get auth/impersonate_service_account" in account
    assert '"${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com"' in account
    assert "gcloud does not impersonate the agents' account" in account
    main = script_code()[script_code().index("main() {") :]
    assert main.index("read_config") < main.index("step_account") < main.index("step_build")
    # AGENT_SA is a name of config/dev/app.env only.
    assert "AGENT_SA" in function("read_config")
    assert "AGENT_SA" not in (REPO_ROOT / "config" / "prod" / "app.env").read_text(encoding="utf-8")


def test_agents_mode_deploys_only_reviewed_code_without_switching_or_pulling():
    checkout = function("step_checkout")
    agents = checkout[checkout.index("if (( AGENTS )); then") :].split("\n  fi\n", 1)[0]
    assert "git fetch origin" in agents
    # Without --branch only origin/main passes; with it, the checks of check_branch (#327).
    without = 'else\n      [[ $(git rev-parse HEAD) == "$(git rev-parse origin/main)" ]] || die "HEAD is not origin/main"'
    assert without in agents
    assert agents.index("git fetch origin") < agents.index("if [[ -n $BRANCH ]]; then") < agents.index("check_branch")
    assert "return 0" in agents
    for body in (agents, function("check_branch")):
        assert "git switch" not in body and "git pull" not in body and "exec bash" not in body
    # The clean tree is checked before the branch of agents' mode.
    assert checkout.index("git status --porcelain") < checkout.index("if (( AGENTS )); then")


def test_agents_mode_never_touches_apis_buckets_or_invoker_policy():
    code = script_code()
    build = function("step_build")
    # The only API call is the owner's, in its own branch.
    assert build.count("gcloud services enable") == 1
    assert build.index("if (( NEED_BUILD_API )); then") < build.index("gcloud services enable")
    assert "gcloud services list" not in code and "gcloud services disable" not in code
    assert '--service-account "projects/${PROJECT_ID}/serviceAccounts/${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com"' in build
    assert '--gcs-source-staging-dir "gs://${PIPELINE_BUCKET}/dev/build/source"' in build
    assert '--gcs-log-dir "gs://${PIPELINE_BUCKET}/dev/build/logs"' in build
    assert '${BUILD_ARGS[@]+"${BUILD_ARGS[@]}"}' in function("build_image")
    cleanup = function("cleanup")
    assert cleanup.index("if (( ! AGENTS )); then") < cleanup.index("gcloud storage rm")
    # Every deploy takes a built image, so only the builds name the account.
    assert "AGENT_SA}@" not in function("step_deploy")
    # NEED_BUILD_API and the project number are the owner's (parse_parts sets the first).
    assert "if { [[ -n $SEL_STEPS ]] || (( DEPLOY_ENTRY || DEPLOY_UI_API || DEPLOY_UI )); } && (( ! AGENTS )); then" in build
    assert "if (( ! AGENTS )); then\n    if (( count > 0 || DEPLOY_ENTRY || DEPLOY_UI_API || DEPLOY_UI )); then" in function("parse_parts")


def test_agents_mode_refuses_prod_before_the_parts_are_read():
    args = function("parse_args")
    assert args.index("agents' mode deploys dev only") < args.index("parse_parts")


def test_gcp_env_falls_back_to_the_main_checkout_in_a_worktree():
    assert 'read_gcp_env "$PWD" "$ENVIRONMENT"' in function("read_setup")
    body = READER.read_text(encoding="utf-8")
    body = body[body.index("read_gcp_env() {") :]
    assert "rev-parse --path-format=absolute --git-common-dir" in body
    assert body.index("if [[ ! -f $path ]]; then") < body.index("git -C")
    assert "copy config/$env/gcp.example.env to it" in body


def test_agents_mode_refuses_when_the_active_account_is_not_the_agents_google_account():
    account = function("step_account")
    agents = account[account.index("if (( AGENTS )); then") : account.index("else")]
    assert '[[ -n $AGENT_GOOGLE_ACCOUNT ]] || die "AGENT_GOOGLE_ACCOUNT is empty in config/${ENVIRONMENT}/gcp.env"' in agents
    assert "gcloud auth list --format='value(account)'" in agents and "status:ACTIVE" not in agents
    assert '[[ $active == "$AGENT_GOOGLE_ACCOUNT" ]]' in agents
    for line in agents.splitlines():
        if "die " in line:
            message = line.split("die ", 1)[1]
            assert "$" not in message.replace("${ENVIRONMENT}", ""), line
    assert "AGENT_GOOGLE_ACCOUNT" in re.search(r'^GCP_ENV_NAMES="([^"]*)"', READER.read_text(encoding="utf-8"), flags=re.MULTILINE).group(1)


# ------------------------------- retry and metadata in the workflow (#15)


def workflow_step(name: str) -> str:
    text = WORKFLOW.read_text(encoding="utf-8")
    start = text.index(f"\n    - {name}:\n")
    end = re.search(r"\n    - \w+:\n", text[start + 1 :])
    return text[start : start + 1 + end.start()]


def test_a_retry_first_writes_only_if_the_link_has_not_changed():
    text = WORKFLOW.read_text(encoding="utf-8")
    claim = workflow_step("claim_link")
    assert "currentDocument:\n            updateTime: '${args.update_time}'" in claim
    assert "fieldPaths: [status, execution, error, updated]" in claim
    # A failed condition ends the execution there: no handler, so no finish, file or row.
    assert "try:" not in claim and "except:" not in claim
    before = text[: text.index("- claim_link:")].split("\nrun_step:")[0]
    for write in ("put_file", "createDocument", "patch_link", "call: track", "call: finish"):
        assert write not in before, write
    assert text.index("- claim_link:") < text.index("- write_request:")


def test_a_new_link_is_unchanged_and_a_retry_creates_no_document():
    assert "next: read_link" in workflow_step("which_run")
    assert '"link_id" in args' in workflow_step("init")
    assert "next: check_link" in workflow_step("has_document")
    for needle in ("args.url", "args.brief", "uuid.generate"):
        assert needle in workflow_step("new_link"), needle
    # #260: the address of the user is read on the way to `prepare`.
    assert "next: prepare" in workflow_step("has_user") and "next: prepare" in workflow_step("set_user")


def test_metadata_is_saved_by_key():
    text = WORKFLOW.read_text(encoding="utf-8")
    body = text[text.index("\nsave_metadata:") : text.index("\nfinish:")]
    assert 'list.concat(mask, "metadata." + key)' in body
    assert "mask: '${mask}'" in body and "mask: [metadata]" not in body


# ------------------------------------------- the two services of the web page (#15)


UI_PARTS = ["ui-api", "ui"]


def test_the_web_page_is_deployed_only_on_request():
    usage = re.search(r'^USAGE="(.*)"$', script_code(), flags=re.MULTILINE).group(1)
    assert "[ui-api] [ui]" in usage
    body = parse_parts_body()
    assert "ui-api | ui)" in body and "dev only" not in body
    # The default run names no web page part.
    default = body[body.index("if (( $# == 0 ))") : body.index("for part in")]
    assert "DEPLOY_UI" not in default


def test_the_backend_is_deployed_before_the_frontend():
    deploy = function("step_deploy")
    assert deploy.index("deploy_ui_service ui-api ") < deploy.index("deploy_ui_service ui ")
    assert 'service_url "linkcast-ui-api-${ENVIRONMENT}"' in deploy


def test_the_script_never_turns_iap_on_or_off_and_checks_both_addresses():
    code = script_code()
    assert "--iap" not in code and "--no-iap" not in code
    # The one grant of the script: an invoker of one service, for prod, never in agents' mode (#288).
    assert code.count("iam-policy-binding") == 1
    grant = function("grant_invoker")
    assert "gcloud run services add-iam-policy-binding" in grant and "--role=roles/run.invoker" in grant
    assert '[[ $ENVIRONMENT == "prod" ]] && (( ! AGENTS )) || return 0' in grant
    assert "projects " not in grant and "allUsers" not in grant
    assert "Iap Enabled: true" in code
    assert 'deploy_ui_service ui-api "$UI_API_SA" /links' in code and 'deploy_ui_service ui "$UI_SA" /' in code
    body = function("deploy_ui_service")
    assert "check_closed" in body and "${INVOKER_ARGS[@]" in body and "--allow-unauthenticated" not in body
    assert "--min-instances=0 --max-instances=1 --max=1 --concurrency=8" in body
    assert "--memory=512Mi --cpu=1" in body
    closed = function("check_closed")
    assert "curl" in closed and "-L" not in closed and '$code != 2*' in closed


def test_the_web_page_has_one_recipe_and_two_images():
    folder = REPO_ROOT / "src" / "linkcast" / "ui"
    assert "linkcast.ui.${UI_SERVICE" in (folder / "Dockerfile").read_text(encoding="utf-8")
    assert "SERVICE=${_SERVICE}" in (folder / "cloudbuild.yaml").read_text(encoding="utf-8")
    for part, service in (("ui-api", "backend"), ("ui", "frontend")):
        assert f"linkcast-{part}:${{COMMIT}},_SERVICE={service}" in script_code()


def test_the_workflow_reads_only_the_address_of_the_user_and_passes_it_to_nothing():
    # #260: the argument holds the id of the user; the address is read with a field
    # mask and reaches the document of the link only, never a step, row or file.
    text = WORKFLOW.read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert 'mask: {fieldPaths: [email]}' in code
    assert code.count("documents/users/") == 1
    assert code.count("user_document") == 2  # the result and the one read of it
    assert code.count(".email") == 1 and 'link_fields["user"]: {stringValue: \'${user_document.fields.email.stringValue}\'}' in code
    assert code.count('link_fields["user"]') == 1
    # A run with no user_id still creates the link, with no user.
    assert '\'${not("user_id" in args)}\'' in code
    assert "fields: '${link_fields}'" in code
    # The detailed execution history would record the variables.
    assert "call_log_level" not in code and "LOG_ALL_CALLS" not in code
    assert "execution-history" not in script_code() and "--call-log-level" not in script_code()


def test_the_entry_is_checked_with_a_wrong_token_that_must_get_401():
    deploy = function("step_deploy")
    assert 'check_wrong_token "linkcast-entry-${ENVIRONMENT}"' in deploy
    body = function("check_wrong_token")
    assert '"Authorization: Bearer wrong-token"' in body and '$code == "401"' in body
    assert "/links" in body and "API_SECRET" not in body


# ------------------------------------------------- the page for each user (#262)


def test_the_backend_loses_its_secret_and_gets_the_audience_of_iap():
    deploy = function("step_deploy")
    backend = deploy[deploy.index("if (( DEPLOY_UI_API )); then") : deploy.index("if (( DEPLOY_UI )); then")]
    assert "--clear-secrets" in backend and "--set-secrets" not in backend
    assert "@IAP_AUDIENCE=${audience}@" in backend
    assert "@ENTRY_URL=${entry_url}@" in backend


def test_the_backend_gets_the_address_of_the_page_empty_only_when_there_is_no_page():
    deploy = function("step_deploy")
    backend = deploy[deploy.index("if (( DEPLOY_UI_API )); then") : deploy.index("if (( DEPLOY_UI )); then")]
    assert "@PAGE_URL=${page_url}@" in backend
    # A list with no match is empty and succeeds; any other error of gcloud stops the deploy.
    read = command(backend, "page_url=$(gcloud run services list")
    assert '--filter="metadata.name=linkcast-ui-${ENVIRONMENT}"' in read and "--format='value(status.url)'" in read
    assert "|| die" in read
    assert backend.index("page_url=$(") < backend.index("deploy_ui_service ui-api")


def test_the_entry_knows_the_account_of_the_backend():
    deploy = command(script_code(), 'gcloud run deploy "linkcast-entry-')
    assert "BACKEND_ACCOUNT=${UI_API_SA}@${PROJECT_ID}.iam.gserviceaccount.com" in deploy


def test_the_frontend_gets_the_two_addresses_and_stops_when_one_is_missing():
    deploy = function("step_deploy")
    frontend = deploy[deploy.index("if (( DEPLOY_UI )); then") :]
    assert "@FEED_URL=${feed_url}@ENTRY_URL=${entry_url}" in frontend
    # Both are read before the deploy, and ``service_url`` stops on an empty one.
    for variable, service, domain in (
        ("feed_url", "linkcast-feed-", "FEED_DOMAIN"), ("entry_url", "linkcast-entry-", "ENTRY_DOMAIN")
    ):
        read = frontend.index(f'{variable}=$(public_url "{service}${{ENVIRONMENT}}" "${domain}")')
        assert read < frontend.index("deploy_ui_service ui ")
    assert '[[ -n $url ]] || die' in function("service_url")


AUDIENCE = """
die() { printf '%s\\n' "$*" >&2; exit 1; }
gcloud() { printf '%s\\n' "$NUMBER"; }
ENVIRONMENT=dev REGION=europe-west1 PROJECT_ID=p
"""


@pytest.mark.parametrize("number, audience", [
    ("123456", "/projects/123456/locations/europe-west1/services/linkcast-ui-dev"),
    ("", None), ("p-1", None), ("12 34", None),
])
def test_the_audience_holds_the_numeric_project_number_and_nothing_else_is_printed(number, audience):
    program = AUDIENCE + function("iap_audience") + "\n}\niap_audience\n"
    result = subprocess.run(
        ["bash", "-c", program], capture_output=True, text=True, env={"NUMBER": number, "PATH": "/usr/bin:/bin"}
    )
    if audience:
        assert (result.returncode, result.stdout) == (0, audience)
    else:
        assert result.returncode == 1 and result.stdout == ""
        assert not number or number not in result.stderr


def test_a_wrong_word_asks_again_and_enter_cancels_without_failed():
    """#293: the same prompt as gcp-deploy.sh."""
    gcp_deploy.check_the_prompt(REPO_ROOT / "pipeline-deploy.sh")


# ------------------------------------------------ a branch in dev (#327)


@pytest.mark.parametrize("check", gcp_deploy.BRANCH_CHECKS, ids=lambda check: check.__name__)
def test_branch_deploy(check, tmp_path):
    check(SCRIPT, tmp_path)


def test_the_usage_line_names_the_branch_before_the_parts():
    assert gcp_deploy.usage_line(SCRIPT).startswith("usage: ./pipeline-deploy.sh --env dev|prod [--branch <name>] [workflow] ")


@pytest.mark.parametrize(
    "parts,selected",
    [
        ([], "workflow=1 entry=1 steps=extraction rewrite audio mp3 feed"),
        (["workflow", "step:mp3"], "workflow=1 entry=0 steps= mp3"),
        (["entry"], "workflow=0 entry=1 steps="),
    ],
)
def test_the_parts_after_a_branch_are_read_as_before(parts, selected):
    for args in (["--env", "dev", "--branch", gcp_deploy.BRANCH, *parts], ["--env", "dev", *parts]):
        result = gcp_deploy.arguments_of(SCRIPT, 1, *args)
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[1] == selected


@pytest.mark.parametrize("parts, agents, total", [
    ([], 0, 13),  # the build and five deploys of the steps, the workflow, the build and deploy of the entry, the checks, three of Cloud Build
    ([], 1, 10),
    (["step:mp3"], 1, 3),
    (["step:audio", "step:mp3"], 1, 4),
    (["ui-api", "ui"], 1, 5),
    (["entry"], 0, 6),
    (["entry"], 1, 3),
    (["workflow"], 0, 2),
])
def test_the_progress_total_counts_the_build_and_the_deploy_of_the_entry(parts, agents, total):
    program = "\n".join([
        f'STEPS="{" ".join(STEPS)}"; SEL_STEPS=""; AGENTS={agents}; DEPLOY_WORKFLOW=0; DEPLOY_ENTRY=0',
        "DEPLOY_UI_API=0; DEPLOY_UI=0; NEED_BUILD_API=0",
        parse_parts_body() + "\n}",
        f"parse_parts {' '.join(parts)}",
        'echo "$PROGRESS_TOTAL"',
    ])
    result = subprocess.run(["bash", "-c", program], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == str(total)


def test_the_workflow_and_the_entry_function_get_the_commit_as_a_label():
    for start in ("gcloud workflows deploy ", 'gcloud run deploy "linkcast-entry-'):
        assert '--labels="commit=${COMMIT}"' in command(script_code(), start)
    # With and without a branch: the deploy does not read BRANCH.
    assert "BRANCH" not in function("step_deploy")
    assert "COMMIT=$(git rev-parse --short=12 HEAD)" in function("step_build")

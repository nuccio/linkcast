"""Checks on the text of the workflow, the images, the configuration and the runbook of
the pipeline. The deploy script is checked by ``tests/test_deploy.py``.
"""

import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE = REPO_ROOT / "src" / "linkcast" / "pipeline"
WORKFLOW = PIPELINE / "workflow.yaml"
SCRIPT = REPO_ROOT / "deploy.sh"
READER = REPO_ROOT / "scripts" / "read-env.sh"
RUNBOOK = REPO_ROOT / "infra" / "pipeline.md"
STEPS = ["extraction", "rewrite", "audio", "mp3", "feed"]

sys.path.insert(0, str(REPO_ROOT / "tests"))
import test_infra_runbook as runbook  # noqa: E402


def test_workflow_lists_the_six_steps_in_order():
    text = WORKFLOW.read_text(encoding="utf-8")
    lists = re.findall(r"step_list: \[([^\]]*)\]", text)
    assert len(lists) == 1
    assert [name.strip() for name in lists[0].split(",")] == STEPS
    # Terraform gives the workflow one address for each step (tests of Terraform).
    assert 'sys.get_env("STEP_URL_" + text.to_upper(step))' in text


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


def test_the_entry_has_its_own_image():
    recipe = (PIPELINE / "entry" / "cloudbuild.yaml").read_text(encoding="utf-8")
    assert "src/linkcast/pipeline/entry/Dockerfile" in recipe
    assert "uv sync --frozen --only-group entry" in (PIPELINE / "entry" / "Dockerfile").read_text(encoding="utf-8")
    assert not (PIPELINE / "entry" / "requirements.txt").exists()


def test_one_image_serves_every_step():
    assert not (PIPELINE / "dockerfiles").exists()
    text = (PIPELINE / "Dockerfile").read_text(encoding="utf-8")
    assert 'linkcast.pipeline.${STEP:?STEP is not set}:create_app()' in text
    assert "src/linkcast/pipeline/Dockerfile" in (PIPELINE / "cloudbuild.yaml").read_text(encoding="utf-8")


def test_config_files_have_the_pipeline_variables_and_no_identifiers():
    names = [
        "ENVIRONMENT", "MOCK_STEPS", "STEP_MAX_RETRIES", "STEP_TIMEOUT_SECONDS",
        "STEP_RETRY_WAIT_SECONDS", "STEP_MAX_INSTANCES", "STEP_CONCURRENCY",
        "DAILY_EPISODE_LIMIT", "TTS_VOICE", "REWRITE_MODEL", "FEED_TITLE", "COVER_FILE", "DIGEST_MAX_ITEMS",
        # The names of the secrets and of the service accounts (#179).
        "FEED_TOKEN_SECRET", "API_SECRET_NAME",
        "FEED_SA", "STEP_SA", "WORKFLOW_SA", "ENTRY_SA", "UI_SA", "UI_API_SA",
        "RELEASE_SA",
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
    assert "./deploy.sh --env dev" in body and "prod-deploy.md" in body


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


def test_the_config_names_the_api_secret_and_never_holds_it():
    for env in ("dev", "prod"):
        assert config_values(env)["API_SECRET_NAME"] == f"linkcast-api-secret-{env}"
        # Only the name of the secret (API_SECRET_NAME) is there, never the token.
        assert not re.search(r"^API_SECRET=", (REPO_ROOT / "config" / env / "app.env").read_text(encoding="utf-8"), flags=re.MULTILINE)


def test_the_reader_requires_a_positive_daily_limit():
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
                "COVER_FILE": r"[A-Za-z0-9._-]+\.png",
                "REWRITE_MODEL": r"[a-z0-9][a-z0-9.-]{0,63}",
                **{key: r"[a-z][a-z0-9-]{4,98}[a-z0-9]" for key in runbook.NAME_VARIABLES},
            }.get(name, r"[A-Za-z0-9,_-]*")
            assert re.fullmatch(pattern, value), (env, name)


def test_step_images_allow_long_requests():
    assert "--timeout 600" in (PIPELINE / "Dockerfile").read_text(encoding="utf-8")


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


def test_the_accounts_of_the_environment_keep_their_names():
    for variable, account in (("STEP_SA", "linkcast-step"), ("ENTRY_SA", "linkcast-entry"), ("WORKFLOW_SA", "linkcast-workflow")):
        for env in ("dev", "prod"):
            assert config_values(env)[variable] == f"{account}-{env}", (env, variable)


def test_storage_grants_are_conditioned_on_the_folder_of_the_account():
    grants = {
        (g["account"], g["bucket"]): g for g in runbook.bucket_grants().values() if g["account"] in ("step", "workflow")
    }
    assert set(grants) == {("workflow", "pipeline"), ("step", "pipeline"), ("step", "feed")}
    for (_, bucket), grant in grants.items():
        # Exactly the folder of the environment: no bucket branch, so no listing.
        assert grant["role"] == "roles/storage.objectUser"
        assert grant["expression"] == f"local.{bucket}_objects"


def test_feed_account_may_list_the_bucket_but_read_only_its_folder():
    grants = [g for g in runbook.bucket_grants().values() if g["account"] == "feed"]
    assert grants == [{
        "account": "feed", "bucket": "feed", "role": "roles/storage.objectViewer",
        "expression": '"${local.list_bucket}${local.feed_objects}"',
    }]


def exclusion(name: str) -> str:
    body = runbook.foundations("logs.tf")
    return body.split(f'resource "google_logging_project_exclusion" "{name}"')[1].split("\nresource ")[0]


def test_exclusion_matches_the_feed_service_of_the_environment():
    body = exclusion("request_log")
    assert 'name    = "linkcast-request-log"' in body
    assert 'resource.labels.service_name="linkcast-feed-${var.environment}"' in body
    assert 'log_id("run.googleapis.com/requests")' in body


def test_a_second_exclusion_covers_the_addresses_sent_to_the_web_page():
    body = exclusion("ui_address")
    for line in ('resource.labels.service_name="linkcast-ui-${var.environment}"', 'httpRequest.requestUrl=~"url(=|%3D)"'):
        assert line in body
    setup = runbook.RUNBOOK.read_text(encoding="utf-8")
    step3 = setup[setup.index("## Step 3:") : setup.index("## Step 4:")]
    removal = setup[setup.index("Then in the console: delete the Logging exclusion") :]
    assert "`linkcast-request-log`" in step3
    assert "`linkcast-ui-address`" in step3 and "`linkcast-ui-address`" in removal


def test_the_reader_accepts_the_title_line_of_the_config_files():
    assert "FEED_TITLE) pattern='^[A-Za-z0-9 ()_-]+$'" in READER.read_text(encoding="utf-8")
    for env in ("dev", "prod"):
        assert re.fullmatch(r"[A-Za-z0-9 ()_-]+", config_values(env)["FEED_TITLE"])


def test_digest_max_items_is_the_cap_of_one_mcp_call():
    assert config_values("dev")["DIGEST_MAX_ITEMS"] == "20"
    assert config_values("prod")["DIGEST_MAX_ITEMS"] == "5"


def test_prod_runs_the_real_steps():
    assert config_values("prod")["MOCK_STEPS"] == ""


def test_workflow_calls_the_five_steps_in_order_and_each_output_is_the_next_input():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "step_list: [extraction, rewrite, audio, mp3, feed]" in text
    assert "abstract" not in text and "brief_empty" not in text
    check = text[text.index("- check_step:") : text.index("- step_failed:")]
    assert "pass_output" in check and "next: continue" in check


def test_the_reader_accepts_a_model_with_dots():
    assert "REWRITE_MODEL) pattern='^[a-z0-9][a-z0-9.-]{0,63}$'" in READER.read_text(encoding="utf-8")


# ------------------------------------------------ agents' mode (#233)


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


def test_the_web_page_has_one_recipe_and_two_images():
    folder = REPO_ROOT / "src" / "linkcast" / "ui"
    assert "linkcast.ui.${UI_SERVICE" in (folder / "Dockerfile").read_text(encoding="utf-8")
    assert "SERVICE=${_SERVICE}" in (folder / "cloudbuild.yaml").read_text(encoding="utf-8")
    script = SCRIPT.read_text(encoding="utf-8")
    assert "_SERVICE=backend" in script and "_SERVICE=frontend" in script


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
    script = SCRIPT.read_text(encoding="utf-8")
    assert "execution-history" not in script and "--call-log-level" not in script


# ------------------------------------------------- the page for each user (#262)


# ------------------------------------------------ a branch in dev (#327)

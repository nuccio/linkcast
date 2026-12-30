"""Checks on the Terraform description of the GCP projects (``infra/terraform/``, #276).

Only the maintainer runs ``terraform plan`` and ``apply``. Here the code is read
as text, and formatted and validated with no credentials and no access to GCP.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TERRAFORM_DIR = REPO_ROOT / "infra" / "terraform"
FOUNDATIONS = TERRAFORM_DIR / "foundations"
SERVICES = TERRAFORM_DIR / "services"
ENVIRONMENTS = ("dev", "prod")
# The roots, two for each environment (foundations and services, #350), and the
# providers each one needs.
PROVIDERS = {
    "dev": ("google",),
    "prod": ("google", "google-beta"),
    "services-dev": ("google",),
    "services-prod": ("google",),
}
ROOTS = tuple(PROVIDERS)
# Lines of a gcp.env that a plan must not ask for: Terraform does not use
# TEST_USER nor, in dev, AGENT_GOOGLE_ACCOUNT, and a file of prod written before
# #298 has no domain.
DOMAINS = ("UI_DOMAIN", "FEED_DOMAIN", "ENTRY_DOMAIN")
OPTIONAL = {"dev": ("AGENT_GOOGLE_ACCOUNT", "TEST_USER", *DOMAINS), "prod": ("TEST_USER", *DOMAINS)}


def code(folder: Path = TERRAFORM_DIR) -> str:
    """The Terraform code under a folder, all of it by default, without the comment lines."""
    files = sorted(path for path in folder.rglob("*.tf") if ".terraform" not in path.parts)
    assert files
    text = "\n".join(path.read_text(encoding="utf-8") for path in files)
    return re.sub(r"^\s*#.*$", "", text, flags=re.MULTILINE)


def code_of(path: Path) -> str:
    """One file, without the comment lines."""
    return re.sub(r"^\s*#.*\n", "", path.read_text(encoding="utf-8"), flags=re.MULTILINE)


def app_env(env: str) -> dict[str, str]:
    text = (REPO_ROOT / "config" / env / "app.env").read_text(encoding="utf-8")
    return dict(re.findall(r"^([A-Z][A-Z0-9_]*)=(.*)$", text, flags=re.MULTILINE))


def config_names(env: str) -> dict[str, str]:
    """The names of the service accounts and of the secrets the foundations of an environment use."""
    names = {
        name: value
        for name, value in app_env(env).items()
        # The account of the sessions (dev only) is not managed by Terraform.
        if name.endswith(("_SA", "_SECRET", "_SECRET_NAME")) and name != "AGENT_SA"
    }
    assert len(names) == 9
    return names


# ---------------------------------------------------------------- terraform


def terraform(tmp_path: Path, *arguments: str) -> None:
    if not shutil.which("terraform"):
        reason = "terraform is not installed (see infra/terraform.md)"
        if os.environ.get("CI"):
            pytest.fail(reason)
        pytest.skip(reason)
    # The working files stay out of the checkout, and of the maintainer's .terraform/.
    env = {**os.environ, "TF_DATA_DIR": str(tmp_path / "data"), "TF_IN_AUTOMATION": "1"}
    result = subprocess.run(
        ["terraform", *arguments], cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_terraform_code_is_formatted(tmp_path):
    terraform(tmp_path, "fmt", "-check", "-diff", "-recursive", "infra/terraform")


@pytest.mark.parametrize("root", ROOTS)
def test_the_terraform_code_is_valid(root, tmp_path, tmp_path_factory, monkeypatch):
    # One download of each provider for the four roots; the lock file still checks it.
    cache = tmp_path_factory.getbasetemp() / "terraform-providers"
    cache.mkdir(exist_ok=True)
    monkeypatch.setenv("TF_PLUGIN_CACHE_DIR", str(cache))
    chdir = f"-chdir={(TERRAFORM_DIR / root).relative_to(REPO_ROOT).as_posix()}"
    terraform(tmp_path, chdir, "init", "-backend=false", "-lockfile=readonly", "-input=false")
    terraform(tmp_path, chdir, "validate")


# ---------------------------------------------------------------- the names


def used_names(folder: Path) -> set[str]:
    return set(re.findall(r'local\.config\["(\w+)"\]', code(folder)))


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_no_name_of_the_config_file_is_written_in_the_code(env):
    text = code()
    assert not [value for value in config_names(env).values() if value in text]


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_every_name_the_foundations_ask_for_is_an_account_or_a_secret(env):
    assert used_names(FOUNDATIONS) <= set(config_names(env))


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_every_name_the_services_ask_for_is_in_the_config_file(env):
    assert used_names(SERVICES) <= set(app_env(env))


def test_only_the_two_modules_read_the_config_file():
    assert used_names(TERRAFORM_DIR) == used_names(FOUNDATIONS) | used_names(SERVICES)


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_every_account_and_secret_of_the_config_file_is_used(env):
    assert set(config_names(env)) <= used_names(FOUNDATIONS)


@pytest.mark.parametrize("root", ROOTS)
def test_both_environments_use_the_same_module(root):
    env = root.removeprefix("services-")
    module = "services" if root.startswith("services-") else "foundations"
    modules = re.findall(r'^module "(\w+)" \{\n(.*?)^\}', code(TERRAFORM_DIR / root), flags=re.MULTILINE | re.DOTALL)
    assert [name for name, _ in modules] == [module]
    assert re.search(rf'^\s*source\s*=\s*"\.\./{module}"$', modules[0][1], flags=re.MULTILINE)
    assert re.search(rf'^\s*environment\s*=\s*"{env}"$', modules[0][1], flags=re.MULTILINE)


def test_the_two_roots_of_the_services_differ_only_in_the_environment():
    for name in ("main.tf", "imports.tf"):
        dev = code_of(TERRAFORM_DIR / "services-dev" / name)
        prod = code_of(TERRAFORM_DIR / "services-prod" / name)
        assert dev.replace('"dev"', '"prod"') == prod, name


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_every_line_of_the_file_of_the_environment_is_declared(env):
    # terraform.sh gives every line of config/<env>/gcp.env as TF_VAR_<NAME>: the
    # foundations declare all of them, and none that the file does not have.
    template = (REPO_ROOT / "config" / env / "gcp.example.env").read_text(encoding="utf-8")
    names = set(re.findall(r"^([A-Z_]+)=", template, flags=re.MULTILINE))
    declared = dict(
        re.findall(r'^variable "([A-Z_]+)" \{\n(.*?)^\}', code(TERRAFORM_DIR / env), flags=re.MULTILINE | re.DOTALL)
    )
    assert set(declared) == names
    for name in OPTIONAL[env]:
        assert re.search(r'^\s*default\s*=\s*""$', declared[name], flags=re.MULTILINE), name


# ---------------------------------------------------------------- the import of dev (#345)


def test_dev_imports_what_exists_and_no_grant_api_or_budget():
    project = "projects/${var.PROJECT_ID}"
    expected = {
        "google_service_account.account[each.key]": (
            "accounts",
            f"{project}/serviceAccounts/${{each.value}}@${{var.PROJECT_ID}}.iam.gserviceaccount.com",
        ),
        "google_storage_bucket.feed": (None, "${var.PROJECT_ID}/${var.BUCKET_NAME}"),
        "google_storage_bucket.pipeline": (None, "${var.PROJECT_ID}/${var.PIPELINE_BUCKET}"),
        "google_secret_manager_secret.secret[each.key]": ("secrets", f"{project}/secrets/${{each.value}}"),
        "google_logging_project_exclusion.request_log": (None, f"{project}/exclusions/linkcast-request-log"),
        "google_logging_project_exclusion.ui_address": (None, f"{project}/exclusions/linkcast-ui-address"),
        "google_firestore_database.default": (None, f"{project}/databases/(default)"),
        "google_bigquery_dataset.linkcast": (None, f"{project}/datasets/linkcast"),
        "google_bigquery_table.step_runs": (None, f"{project}/datasets/linkcast/tables/step_runs"),
        "google_artifact_registry_repository.linkcast": (
            None,
            f"{project}/locations/${{var.REGION}}/repositories/linkcast",
        ),
    }
    found = {}
    for body in re.findall(r"^import \{\n(.*?)^\}", code(TERRAFORM_DIR / "dev"), flags=re.MULTILINE | re.DOTALL):
        fields = dict(re.findall(r'^\s*(\w+)\s*=\s*"?(.*?)"?$', body, flags=re.MULTILINE))
        each = fields.get("for_each", "").removeprefix("module.foundations.") or None
        address = fields["to"].removeprefix("module.foundations.")
        assert address not in found, address
        found[address] = (each, fields["id"])
    assert found == expected

    # Every resource of the module is imported, except those that are safe to add again.
    added = ("google_project_service", "google_billing_budget")
    # The release account and its trigger never existed by hand (#356).
    new = ("google_service_account.release", "google_cloudbuild_trigger.release")
    declared = {
        f"{kind}.{name}"
        for kind, name in re.findall(r'^resource "(\w+)" "(\w+)"', code(FOUNDATIONS), flags=re.MULTILINE)
        if not kind.endswith("_iam_member") and kind not in added and f"{kind}.{name}" not in new
    }
    assert {address.split("[")[0] for address in found} == declared
    # 16 resources: the two blocks with for_each stand for the accounts and the secrets.
    names = config_names("dev")
    accounts = [name for name in names if name.endswith("_SA") and name != "RELEASE_SA"]
    secrets = [name for name in names if not name.endswith("_SA")]
    assert len(found) - 2 + len(accounts) + len(secrets) == 16
    assert "RELEASE" not in code(TERRAFORM_DIR / "dev") and "release" not in code(TERRAFORM_DIR / "dev")


# ---------------------------------------------------------------- what is never there


def test_the_agents_account_is_nowhere():
    for path in [*TERRAFORM_DIR.rglob("*.tf"), REPO_ROOT / "config" / "prod" / "gcp.example.env"]:
        text = path.read_text(encoding="utf-8")
        for word in ("AGENT_SA", "linkcast-agent"):
            assert word not in text, (path.name, word)


def test_the_agents_google_account_is_only_an_unused_variable_of_dev():
    # It is a line of config/dev/gcp.env, so it is declared; nothing reads it.
    assert "AGENT_GOOGLE_ACCOUNT" not in (REPO_ROOT / "config" / "prod" / "gcp.example.env").read_text(encoding="utf-8")
    mentions = [
        (path.relative_to(TERRAFORM_DIR).as_posix(), line)
        for path in TERRAFORM_DIR.rglob("*.tf")
        for line in path.read_text(encoding="utf-8").splitlines()
        if "AGENT_GOOGLE_ACCOUNT" in line
    ]
    assert mentions == [("dev/main.tf", 'variable "AGENT_GOOGLE_ACCOUNT" {')]


@pytest.mark.parametrize(
    "word",
    [
        "google_secret_manager_secret_version",
        "google_service_account_key",
        "allAuthenticatedUsers",
    ],
)
def test_no_secret_value_no_key_and_no_grant_to_every_account(word):
    assert word not in code()


def test_the_one_public_grant_is_the_one_of_the_feed_and_the_entry():
    # "allUsers" is written once in all the code, as the member of this block.
    assert code().count("allUsers") == 1
    grant = resource("google_cloud_run_v2_service_iam_member", "public")
    assert grant in code_of(SERVICES / "access.tf")
    assert re.search(r'^\s*member\s*=\s*"allUsers"$', grant, flags=re.MULTILINE)
    assert re.search(r'^\s*role\s*=\s*"roles/run\.invoker"$', grant, flags=re.MULTILINE)
    assert re.search(r"^\s*for_each\s*=\s*local\.public_services$", grant, flags=re.MULTILINE)
    assert re.search(
        r"^\s*name\s*=\s*google_cloud_run_v2_service\.public\[each\.key\]\.name$", grant, flags=re.MULTILINE
    )
    assert list(entries("public_services")) == ["feed", "entry"]


# ---------------------------------------------------------------- deletion


def resource(kind: str, name: str) -> str:
    match = re.search(rf'^resource "{kind}" "{name}" \{{\n.*?^\}}', code(), flags=re.DOTALL | re.MULTILINE)
    assert match, f"no resource {kind}.{name}"
    return match.group(0)


@pytest.mark.parametrize(
    "kind, name",
    [
        ("google_storage_bucket", "feed"),
        ("google_storage_bucket", "pipeline"),
        ("google_firestore_database", "default"),
    ],
)
def test_the_buckets_and_firestore_are_protected_from_deletion(kind, name):
    body = resource(kind, name)
    assert re.search(r"prevent_destroy\s*=\s*true", body)
    assert re.search(r'deletion_policy\s*=\s*"PREVENT"', body)
    assert not re.search(r"force_destroy\s*=\s*true", body)


def test_firestore_has_its_own_delete_protection():
    body = resource("google_firestore_database", "default")
    assert re.search(r'delete_protection_state\s*=\s*"DELETE_PROTECTION_ENABLED"', body)


# ---------------------------------------------------------------- the services (#350)


STEPS = ("extraction", "rewrite", "audio", "mp3", "feed")
# The blocks of the nine services, and what each one ignores besides the fields
# that gcloud writes.
BLOCKS = {"public": ("ingress",), "internal": (), "ui": ()}
WRITTEN_BY_GCLOUD = ("client", "client_version", "template[0].containers[0].image", "template[0].labels")
ENV_NAMES = {
    "feed": ("AUDIO_BUCKET", "AUDIO_PREFIX", "FEED_TITLE", "COVER_FILE"),
    "entry": ("WORKFLOW", "ENVIRONMENT", "DAILY_EPISODE_LIMIT", "DIGEST_MAX_ITEMS", "BACKEND_ACCOUNT"),
    "step": (
        "STEP", "ENVIRONMENT", "MOCK_STEPS", "PIPELINE_BUCKET", "FEED_BUCKET", "TTS_VOICE", "REWRITE_MODEL",
        "GOOGLE_CLOUD_PROJECT",
    ),
    "ui_api": (
        "ENVIRONMENT", "PIPELINE_BUCKET", "FEED_BUCKET", "ENTRY_URL", "IAP_AUDIENCE", "PAGE_URL",
        "DAILY_EPISODE_LIMIT", "GOOGLE_CLOUD_PROJECT",
    ),
    "ui": ("ENVIRONMENT", "API_URL", "FEED_URL", "ENTRY_URL"),
}


def entries(local: str) -> dict[str, str]:
    """The entries written by name in a map of the services, each with its text."""
    text = code_of(SERVICES / "run.tf")
    if local == "public_services":
        block = re.search(r"^  public_services = \{\n(.*?)^  \}\n", text, flags=re.DOTALL | re.MULTILINE)
        return dict(re.findall(r"^    (\w+) = \{\n(.*?)^    \}\n", block.group(1), flags=re.DOTALL | re.MULTILINE))
    block = re.search(r"^  internal_services = merge\(\n(.*?)^  \)\n", text, flags=re.DOTALL | re.MULTILINE)
    named = dict(re.findall(r"^      (\w+) = \{\n(.*?)^      \}\n", block.group(1), flags=re.DOTALL | re.MULTILINE))
    step = re.search(r"^      for step in local\.steps : step => \{\n(.*?)^      \}\n", block.group(1), flags=re.DOTALL | re.MULTILINE)
    return {"step": step.group(1), **named}


def env_of(body: str) -> list[str]:
    block = re.search(r"^ +env = \{\n(.*?)^ +\}\n", body, flags=re.DOTALL | re.MULTILINE)
    return re.findall(r"^ +([A-Z_]+)\s*=", block.group(1), flags=re.MULTILINE)


def test_each_service_has_the_variables_of_the_deploy_and_no_other():
    services = {**entries("public_services"), **entries("internal_services")}
    found = {name: env_of(body) for name, body in services.items()}
    found["ui"] = re.findall(r'\benv \{\n\s*name\s*=\s*"(\w+)"', resource("google_cloud_run_v2_service", "ui"))
    assert found == {name: list(variables) for name, variables in ENV_NAMES.items()}
    for name in ("public", "internal"):
        body = resource("google_cloud_run_v2_service", name)
        assert re.findall(r'dynamic "env" \{\n\s*for_each\s*=\s*each\.value\.env$', body, flags=re.MULTILINE)
        assert len(re.findall(r"\benv\b \{", body)) == 0


def test_no_service_receives_a_secret():
    text = code(SERVICES)
    for word in ("value_source", "secret_key_ref", "volumes", "google_secret_manager", "API_SECRET", "FEED_TOKEN"):
        assert word not in text, word


def test_the_entry_serves_one_request_at_a_time_on_one_instance():
    assert re.search(r"^\s*concurrency\s*=\s*1$", entries("public_services")["entry"], flags=re.MULTILINE)
    body = resource("google_cloud_run_v2_service", "public")
    assert re.search(r"max_instance_request_concurrency\s*=\s*each\.value\.concurrency", body)
    # Both maxima: the one of the service and the one of the revision (#174).
    assert re.findall(r"max_instance_count\s*=\s*(\S+)", body) == ["1", "1"]


def ignored(body: str) -> list[str]:
    block = re.search(r"ignore_changes\s*=\s*\[(.*?)\]\n", body, flags=re.DOTALL)
    assert block
    return sorted(item.strip() for item in block.group(1).split(",") if item.strip())


@pytest.mark.parametrize("name", BLOCKS)
def test_an_apply_keeps_the_images_and_the_ingress_that_it_does_not_own(name):
    body = resource("google_cloud_run_v2_service", name)
    assert ignored(body) == sorted((*WRITTEN_BY_GCLOUD, *BLOCKS[name]))


def test_an_apply_keeps_the_source_of_the_workflow():
    assert ignored(resource("google_workflows_workflow", "episode")) == ["source_contents"]


def test_iap_is_on_for_the_page_only():
    assert re.search(r"^\s*iap_enabled\s*=\s*true$", resource("google_cloud_run_v2_service", "ui"), flags=re.MULTILINE)
    assert code().count("iap_enabled") == 1


def test_the_services_and_the_workflow_are_protected_from_deletion():
    bodies = [resource("google_cloud_run_v2_service", name) for name in BLOCKS]
    bodies.append(resource("google_workflows_workflow", "episode"))
    for body in bodies:
        assert re.search(r"^\s*deletion_protection\s*=\s*true$", body, flags=re.MULTILINE)


def test_the_module_has_these_services_and_grants_and_no_other_resource():
    kinds = re.findall(r'^resource "(\w+)" "(\w+)"', code(SERVICES), flags=re.MULTILINE)
    assert sorted(kinds) == sorted(
        [("google_cloud_run_v2_service", name) for name in BLOCKS]
        + [("google_workflows_workflow", "episode")]
        + [("google_cloud_run_v2_service_iam_member", name) for name in ("step", "ui_api", "iap", "public")]
    )


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_the_nine_imports_are_the_services_and_no_workflow_or_grant(env):
    found = []
    for body in re.findall(r"^import \{\n(.*?)^\}", code(TERRAFORM_DIR / f"services-{env}"), flags=re.MULTILINE | re.DOTALL):
        fields = dict(re.findall(r'^\s*(\w+)\s*=\s*"?(.*?)"?$', body, flags=re.MULTILINE))
        found.append((fields["to"].removeprefix("module.services."), fields.get("for_each"), fields["id"]))
    location = "projects/${var.PROJECT_ID}/locations/${var.REGION}"
    service = "google_cloud_run_v2_service"
    assert sorted(found, key=lambda item: item[0]) == [
        (f"{service}.internal[each.key]", "module.services.internal", f"{location}/services/${{each.value}}"),
        (f"{service}.public[each.key]", "module.services.public", f"{location}/services/${{each.value}}"),
        (f"{service}.ui", None, f"{location}/services/${{module.services.ui}}"),
    ]
    # The two blocks with for_each stand for the feed and the entry (2), the five
    # steps and the backend (6): with the page, 9. The provider cannot import a
    # workflow: it is deleted and created again.
    steps = re.search(r"^\s*steps\s*=\s*\[(.*)\]$", code(SERVICES), flags=re.MULTILINE).group(1)
    assert re.findall(r'"(\w+)"', steps) == list(STEPS)
    assert list(entries("internal_services")) == ["step", "ui_api"]
    assert len(entries("public_services")) + len(STEPS) + 1 + 1 == 9
    outputs = code_of(SERVICES / "outputs.tf")
    assert re.search(r"for step in local\.steps :", outputs) and "ui_api" in outputs


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_the_provider_of_the_services_adds_no_label(env):
    # deploy.sh replaces the labels of the workflow: the next plan would differ.
    assert re.search(r"^\s*add_terraform_attribution_label\s*=\s*false$", code(TERRAFORM_DIR / f"services-{env}"), re.MULTILINE)


@pytest.mark.parametrize("env, kept", [("dev", 2), ("prod", 10)])
def test_the_number_of_images_kept(env, kept):
    assert re.search(rf"^\s*images_kept\s*=\s*{kept}$", code(TERRAFORM_DIR / env), flags=re.MULTILINE)
    repository = resource("google_artifact_registry_repository", "linkcast")
    assert re.search(r"keep_count\s*=\s*var\.images_kept", repository)
    # dev keeps the policy it has: its id comes from the number.
    assert '"keep-last-${var.images_kept}"' in repository


# ---------------------------------------------------------------- the release trigger (#356)


RELEASE_SCRIPT = FOUNDATIONS / "release.sh"


def release_code() -> str:
    return code_of(FOUNDATIONS / "release.tf")


def test_the_release_trigger_needs_approval_and_has_no_repository():
    body = resource("google_cloudbuild_trigger", "release")
    assert re.search(r"approval_config \{\n\s*approval_required = true\n", body)
    assert re.search(r'^\s*name\s*=\s*"linkcast-release-\$\{var\.environment\}"$', body, flags=re.MULTILINE)
    assert re.search(r"^\s*service_account\s*=\s*google_service_account\.release\.id$", body, flags=re.MULTILINE)
    for word in (
        "github", "source_to_build", "trigger_template", "repository_event_config", "git_file_source",
        "pubsub_config", "webhook_config", "bitbucket", "gitlab", "filename",
    ):
        assert word not in body, word
    assert re.search(r'_TAG\s*=\s*"none"', body) and re.search(r'_SETTINGS\s*=\s*"unchanged"', body)
    assert 'logging = "CLOUD_LOGGING_ONLY"' in body and 'timeout = "2400s"' in body
    # What is typed at "Run" reaches the script through env only.
    assert '"TAG=$_TAG"' in body and '"SETTINGS=$_SETTINGS"' in body
    assert re.search(r'script\s*=\s*file\("\$\{path\.module\}/release\.sh"\)', body)


def test_the_release_account_has_these_roles_and_no_other():
    text = release_code()
    grants = dict(re.findall(r'^resource "(\w+_iam_member)" "release" \{\n(.*?)^\}', text, re.MULTILINE | re.DOTALL))
    assert set(grants) == {
        "google_project_iam_member", "google_artifact_registry_repository_iam_member",
        "google_storage_bucket_iam_member", "google_service_account_iam_member",
    }
    assert sorted(re.findall(r'"(roles/[\w.]+)"', grants["google_project_iam_member"])) == [
        "roles/cloudbuild.builds.editor", "roles/logging.logWriter", "roles/run.developer",
        "roles/storage.bucketViewer", "roles/workflows.editor",
    ]
    repository = grants["google_artifact_registry_repository_iam_member"]
    assert re.findall(r'"(roles/[\w.]+)"', repository) == ["roles/artifactregistry.writer"]
    assert "google_artifact_registry_repository.linkcast.repository_id" in repository
    bucket = grants["google_storage_bucket_iam_member"]
    assert re.findall(r'"(roles/[\w.]+)"', bucket) == ["roles/storage.objectAdmin"]
    assert "google_storage_bucket.pipeline.name" in bucket and "google_storage_bucket.feed" not in text
    assert "${local.list_bucket}" in bucket and "/objects/${var.environment}/build/')" in bucket
    actas = grants["google_service_account_iam_member"]
    assert re.findall(r'"(roles/[\w.]+)"', actas) == ["roles/iam.serviceAccountUser"]
    assert "for key, account in google_service_account.account : key => account.name" in actas
    assert "release = google_service_account.release.name" in actas
    # No other grant in any file names the account.
    everything = code()
    assert everything.count("local.release_member") == 4
    assert everything.count("google_service_account.release.email") == 1
    # 16 resources: the account, 5 + 1 + 1 grants, 7 actAs (six accounts and itself) and the trigger.
    accounts = [name for name in config_names("dev") if name.endswith("_SA") and name != "RELEASE_SA"]
    assert 1 + 5 + 1 + 1 + (len(accounts) + 1) + 1 == 16


def test_the_step_image_is_pinned_by_version_and_digest():
    body = resource("google_cloudbuild_trigger", "release")
    (image,) = re.findall(r'^\s*name\s*=\s*"(gcr\.io/[^"]+)"$', body, flags=re.MULTILINE)
    assert re.fullmatch(
        r"gcr\.io/google\.com/cloudsdktool/google-cloud-cli:\d+\.\d+\.\d+-slim@sha256:[0-9a-f]{64}", image
    )


def test_the_release_step_parses():
    result = subprocess.run(["bash", "-n", str(RELEASE_SCRIPT)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


def release_step(tmp_path: Path, tag: str = "none", settings: str = "unchanged"):
    """release.sh with a fake git, whose clone holds a fake deploy.sh."""
    shims, workspace = tmp_path / "shims", tmp_path / "workspace"
    shims.mkdir()
    workspace.mkdir()
    git = shims / "git"
    git.write_text(
        "#!/bin/bash\n"
        'if [[ $1 == clone ]]; then\n'
        '  d=${@: -1}; mkdir -p "$d/config/dev"\n'
        '  printf \'#!/bin/bash\\necho "deploy $*"\\n\' >"$d/deploy.sh"; chmod +x "$d/deploy.sh"\n'
        "else echo 'Commit abc: a title'; fi\n"
    )
    git.chmod(0o755)
    script = tmp_path / "release.sh"
    script.write_text(RELEASE_SCRIPT.read_text(encoding="utf-8").replace("/workspace", str(workspace)))
    env = {
        "PATH": f"{shims}:{os.environ['PATH']}", "ENVIRONMENT": "dev", "PROJECT_ID": "p", "REGION": "r",
        "BUCKET_NAME": "b", "PIPELINE_BUCKET": "pb", "TAG": tag, "SETTINGS": settings,
    }
    result = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, check=False)
    return result, workspace / "linkcast"


@pytest.mark.parametrize("tag, settings, arguments", [
    ("none", "unchanged", ""),
    ("none", "applied", " --settings-applied"),
    ("prod-2026-01-01", "unchanged", " --tag prod-2026-01-01"),
    ("prod-2026-01-01", "applied", " --settings-applied --tag prod-2026-01-01"),
])
def test_the_release_step_runs_the_deploy_with_the_values_of_the_run_form(tag, settings, arguments, tmp_path):
    result, clone = release_step(tmp_path, tag, settings)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["Commit abc: a title", f"deploy --env dev --unattended{arguments}"]
    assert (clone / "config" / "dev" / "gcp.env").read_text().splitlines() == [
        'PROJECT_ID="p"', 'REGION="r"', 'BUCKET_NAME="b"', 'PIPELINE_BUCKET="pb"',
    ]


@pytest.mark.parametrize("settings", ["", "yes", "Applied"])
def test_the_release_step_refuses_an_unknown_value_of_settings(settings, tmp_path):
    result, _ = release_step(tmp_path, settings=settings)
    assert result.returncode == 1 and "deploy " not in result.stdout
    assert "_SETTINGS must be applied or unchanged" in result.stderr


# ---------------------------------------------------------------- versions


@pytest.mark.parametrize("root", ROOTS)
def test_terraform_and_the_providers_are_pinned_to_one_version(root):
    main = (TERRAFORM_DIR / root / "main.tf").read_text(encoding="utf-8")
    assert re.search(r'required_version\s*=\s*"= 1\.17\.3"', main)
    assert re.findall(r'source\s*=\s*"hashicorp/([\w-]+)"', main) == list(PROVIDERS[root])
    assert len(re.findall(r'^\s*version\s*=\s*"= 8\.12\.0"', main, re.MULTILINE)) == len(PROVIDERS[root])


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_the_state_of_the_services_is_not_the_one_of_the_foundations(env):
    for root, prefix in ((env, "linkcast"), (f"services-{env}", "linkcast-services")):
        assert re.findall(r'^\s*prefix\s*=\s*"([\w-]+)"$', code(TERRAFORM_DIR / root), re.MULTILINE) == [prefix]


def locked(root: str) -> dict[str, str]:
    """The provider blocks of the lock file of a root."""
    lock = (TERRAFORM_DIR / root / ".terraform.lock.hcl").read_text(encoding="utf-8")
    return dict(re.findall(r'^provider "([^"]+)" \{\n(.*?)^\}', lock, flags=re.DOTALL | re.MULTILINE))


@pytest.mark.parametrize("root", ROOTS)
def test_the_lock_file_has_the_providers_for_the_two_platforms(root):
    blocks = locked(root)
    assert set(blocks) == {f"registry.terraform.io/hashicorp/{name}" for name in PROVIDERS[root]}
    for block in blocks.values():
        assert re.search(r'version\s*=\s*"8\.12\.0"', block)
        # One "h1" hash for each platform: the Mac (darwin_arm64) and CI (linux_amd64).
        assert len(re.findall(r'"h1:', block)) == 2


def test_dev_and_prod_lock_the_same_provider():
    google = "registry.terraform.io/hashicorp/google"
    assert locked("services-dev")[google] == locked("services-prod")[google]
    assert len({locked(root)[google] for root in ROOTS}) == 1


# ---------------------------------------------------------------- the website (#291)


# The site id and the domains are written in no tracked file (#309).
WEBSITE_VARIABLES = ("WEBSITE_SITE_ID", "WEBSITE_DOMAIN", "WEBSITE_REDIRECT_DOMAINS")


def test_the_website_has_one_address_and_its_redirects_from_variables():
    main = resource("google_firebase_hosting_custom_domain", "main")
    assert re.search(r"^\s*custom_domain\s*=\s*var\.WEBSITE_DOMAIN$", main, flags=re.MULTILINE)
    assert "redirect_target" not in main
    redirect = resource("google_firebase_hosting_custom_domain", "redirect")
    assert re.search(
        r'^\s*for_each\s*=\s*toset\(split\(",", var\.WEBSITE_REDIRECT_DOMAINS\)\)$',
        redirect,
        flags=re.MULTILINE,
    )
    assert re.search(
        r"redirect_target\s*=\s*google_firebase_hosting_custom_domain\.main\.custom_domain", redirect
    )
    assert "(var.WEBSITE_DOMAIN) = google_firebase_hosting_custom_domain.main" in code()


def test_the_site_id_is_a_variable():
    site = resource("google_firebase_hosting_site", "website")
    assert re.search(r"^\s*site_id\s*=\s*var\.WEBSITE_SITE_ID$", site, flags=re.MULTILINE)


def test_the_website_variables_have_no_default():
    # A default would let a plan replace the site or a domain.
    for name in WEBSITE_VARIABLES:
        match = re.search(rf'^variable "{name}" \{{\n(.*?)^\}}', code(), flags=re.DOTALL | re.MULTILINE)
        assert match, name
        assert "default" not in match.group(1), name


def test_an_apply_does_not_wait_for_the_dns():
    for name in ("main", "redirect"):
        body = resource("google_firebase_hosting_custom_domain", name)
        assert re.search(r"wait_dns_verification\s*=\s*false", body)


def test_the_runbook_enables_early_the_apis_that_the_code_declares():
    declared = re.findall(r'"([a-z]+\.googleapis\.com)"', (FOUNDATIONS / "apis.tf").read_text())
    runbook = (REPO_ROOT / "infra" / "terraform.md").read_text()
    link = runbook.index("gcloud billing projects link ")
    state = runbook.index("gcloud storage buckets create ")
    commands = re.findall(r"^gcloud services enable (.+)$", runbook[link:state], re.MULTILINE)
    assert len(commands) == 1
    assert sorted(re.findall(r"\S+\.googleapis\.com", commands[0])) == sorted(declared)
    assert commands[0].endswith('--project "$PROJECT_ID"')

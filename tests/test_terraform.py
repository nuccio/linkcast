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
# The roots, one for each environment, and the providers each one needs.
PROVIDERS = {"dev": ("google",), "prod": ("google", "google-beta")}
ENVIRONMENTS = tuple(PROVIDERS)
# Lines of a gcp.env that a plan must not ask for: Terraform does not use them in
# dev, and a file of prod written before #298 has no domain.
DOMAINS = ("UI_DOMAIN", "FEED_DOMAIN", "ENTRY_DOMAIN")
OPTIONAL = {"dev": ("AGENT_GOOGLE_ACCOUNT", "TEST_USER", *DOMAINS), "prod": DOMAINS}


def code(folder: Path = TERRAFORM_DIR) -> str:
    """The Terraform code under a folder, all of it by default, without the comment lines."""
    files = sorted(path for path in folder.rglob("*.tf") if ".terraform" not in path.parts)
    assert files
    text = "\n".join(path.read_text(encoding="utf-8") for path in files)
    return re.sub(r"^\s*#.*$", "", text, flags=re.MULTILINE)


def config_names(env: str) -> dict[str, str]:
    """The names of the service accounts and of the secrets the foundations of an environment use."""
    text = (REPO_ROOT / "config" / env / "app.env").read_text(encoding="utf-8")
    values = dict(re.findall(r"^([A-Z][A-Z0-9_]*)=(.*)$", text, flags=re.MULTILINE))
    names = {
        name: value
        for name, value in values.items()
        # The account of the sessions (dev only) is not managed by Terraform.
        if name.endswith(("_SA", "_SECRET", "_SECRET_NAME")) and name != "AGENT_SA"
    }
    assert len(names) == 8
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


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_the_terraform_code_is_valid(env, tmp_path):
    chdir = f"-chdir={(TERRAFORM_DIR / env).relative_to(REPO_ROOT).as_posix()}"
    terraform(tmp_path, chdir, "init", "-backend=false", "-lockfile=readonly", "-input=false")
    terraform(tmp_path, chdir, "validate")


# ---------------------------------------------------------------- the names


def used_names() -> set[str]:
    return set(re.findall(r'local\.config\["(\w+)"\]', code()))


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_no_name_of_the_config_file_is_written_in_the_code(env):
    text = code()
    assert not [value for value in config_names(env).values() if value in text]


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_every_name_the_code_asks_for_is_in_the_config_file(env):
    assert used_names() <= set(config_names(env))


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_every_account_and_secret_of_the_config_file_is_used(env):
    assert set(config_names(env)) <= used_names()


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_both_environments_use_the_same_module(env):
    modules = re.findall(r'^module "(\w+)" \{\n(.*?)^\}', code(TERRAFORM_DIR / env), flags=re.MULTILINE | re.DOTALL)
    assert [name for name, _ in modules] == ["foundations"]
    assert re.search(r'^\s*source\s*=\s*"\.\./foundations"$', modules[0][1], flags=re.MULTILINE)
    assert re.search(rf'^\s*environment\s*=\s*"{env}"$', modules[0][1], flags=re.MULTILINE)


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_every_line_of_the_file_of_the_environment_is_declared(env):
    # Terraform reads config/<env>/gcp.env (-var-file) and warns about a name it does not know.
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
    declared = {
        f"{kind}.{name}"
        for kind, name in re.findall(r'^resource "(\w+)" "(\w+)"', code(FOUNDATIONS), flags=re.MULTILINE)
        if not kind.endswith("_iam_member") and kind not in added
    }
    assert {address.split("[")[0] for address in found} == declared
    # 16 resources: the two blocks with for_each stand for the accounts and the secrets.
    names = config_names("dev")
    accounts = [name for name in names if name.endswith("_SA")]
    assert len(found) - 2 + len(accounts) + (len(names) - len(accounts)) == 16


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
        "allUsers",
        "allAuthenticatedUsers",
    ],
)
def test_no_secret_value_no_key_and_no_public_grant(word):
    assert word not in code()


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


# ---------------------------------------------------------------- versions


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_terraform_and_the_providers_are_pinned_to_one_version(env):
    main = (TERRAFORM_DIR / env / "main.tf").read_text(encoding="utf-8")
    assert re.search(r'required_version\s*=\s*"= 1\.17\.3"', main)
    assert re.findall(r'source\s*=\s*"hashicorp/([\w-]+)"', main) == list(PROVIDERS[env])
    assert len(re.findall(r'^\s*version\s*=\s*"= 8\.12\.0"', main, re.MULTILINE)) == len(PROVIDERS[env])


def locked(env: str) -> dict[str, str]:
    """The provider blocks of the lock file of an environment."""
    lock = (TERRAFORM_DIR / env / ".terraform.lock.hcl").read_text(encoding="utf-8")
    return dict(re.findall(r'^provider "([^"]+)" \{\n(.*?)^\}', lock, flags=re.DOTALL | re.MULTILINE))


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_the_lock_file_has_the_providers_for_the_two_platforms(env):
    blocks = locked(env)
    assert set(blocks) == {f"registry.terraform.io/hashicorp/{name}" for name in PROVIDERS[env]}
    for block in blocks.values():
        assert re.search(r'version\s*=\s*"8\.12\.0"', block)
        # One "h1" hash for each platform: the Mac (darwin_arm64) and CI (linux_amd64).
        assert len(re.findall(r'"h1:', block)) == 2


def test_dev_and_prod_lock_the_same_provider():
    google = "registry.terraform.io/hashicorp/google"
    assert locked("dev")[google] == locked("prod")[google]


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

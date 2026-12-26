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
PROD = TERRAFORM_DIR / "prod"
LOCK_FILE = PROD / ".terraform.lock.hcl"


def code() -> str:
    """All the Terraform code, without the comment lines."""
    files = sorted(path for path in TERRAFORM_DIR.rglob("*.tf") if ".terraform" not in path.parts)
    assert files
    text = "\n".join(path.read_text(encoding="utf-8") for path in files)
    return re.sub(r"^\s*#.*$", "", text, flags=re.MULTILINE)


def config_names() -> dict[str, str]:
    """The names of the service accounts and of the secrets of prod."""
    text = (REPO_ROOT / "config" / "prod" / "app.env").read_text(encoding="utf-8")
    values = dict(re.findall(r"^([A-Z][A-Z0-9_]*)=(.*)$", text, flags=re.MULTILINE))
    names = {
        name: value
        for name, value in values.items()
        if name.endswith(("_SA", "_SECRET", "_SECRET_NAME"))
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


def test_the_terraform_code_is_valid(tmp_path):
    chdir = f"-chdir={PROD.relative_to(REPO_ROOT).as_posix()}"
    terraform(tmp_path, chdir, "init", "-backend=false", "-lockfile=readonly", "-input=false")
    terraform(tmp_path, chdir, "validate")


# ---------------------------------------------------------------- the names


def used_names() -> set[str]:
    return set(re.findall(r'local\.config\["(\w+)"\]', code()))


def test_no_name_of_the_config_file_is_written_in_the_code():
    text = code()
    assert not [value for value in config_names().values() if value in text]


def test_every_name_the_code_asks_for_is_in_the_config_file():
    assert used_names() <= set(config_names())


def test_every_account_and_secret_of_the_config_file_is_used():
    assert set(config_names()) <= used_names()


def test_every_line_of_the_file_of_prod_is_declared():
    # Terraform reads config/prod/gcp.env (-var-file) and warns about a name it does not know.
    template = (REPO_ROOT / "config" / "prod" / "gcp.example.env").read_text(encoding="utf-8")
    names = set(re.findall(r"^([A-Z_]+)=", template, flags=re.MULTILINE))
    declared = dict(re.findall(r'^variable "([A-Z_]+)" \{\n(.*?)^\}', code(), flags=re.MULTILINE | re.DOTALL))
    assert set(declared) == names
    # A file written before #298 has no domain: the plan must not ask for one.
    for name in ("UI_DOMAIN", "FEED_DOMAIN", "ENTRY_DOMAIN"):
        assert re.search(r'^\s*default\s*=\s*""$', declared[name], flags=re.MULTILINE), name


# ---------------------------------------------------------------- what is never there


def test_the_agents_account_is_nowhere():
    for path in [*TERRAFORM_DIR.rglob("*.tf"), REPO_ROOT / "config" / "prod" / "gcp.example.env"]:
        text = path.read_text(encoding="utf-8")
        for word in ("AGENT_SA", "AGENT_GOOGLE_ACCOUNT", "linkcast-agent"):
            assert word not in text, (path.name, word)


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


def test_terraform_and_the_providers_are_pinned_to_one_version():
    main = (PROD / "main.tf").read_text(encoding="utf-8")
    assert re.search(r'required_version\s*=\s*"= 1\.17\.3"', main)
    assert len(re.findall(r'^\s*version\s*=\s*"= 8\.12\.0"', main, re.MULTILINE)) == 2


def test_the_lock_file_has_the_providers_for_the_two_platforms():
    lock = LOCK_FILE.read_text(encoding="utf-8")
    blocks = dict(re.findall(r'^provider "([^"]+)" \{\n(.*?)^\}', lock, flags=re.DOTALL | re.MULTILINE))
    names = ("google", "google-beta")
    assert set(blocks) == {f"registry.terraform.io/hashicorp/{name}" for name in names}
    for block in blocks.values():
        assert re.search(r'version\s*=\s*"8\.12\.0"', block)
        # One "h1" hash for each platform: the Mac (darwin_arm64) and CI (linux_amd64).
        assert len(re.findall(r'"h1:', block)) == 2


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

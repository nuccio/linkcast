"""Checks that git ignores the local file of runbook values (``gcp.env``) and an old ``setup.sh``.

``git check-ignore --no-index`` looks at the patterns only, not at what is
tracked, so the checks hold whatever is in the index.
"""

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def is_ignored(path: str) -> bool:
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", "-q", path],
        cwd=REPO_ROOT,
        check=False,
    )
    assert result.returncode in (0, 1), result.returncode
    return result.returncode == 0


def test_local_values_file_is_ignored_in_any_folder():
    assert is_ignored("setup.sh")
    assert is_ignored("infra/setup.sh")


def test_gcp_env_is_ignored_in_any_folder():
    assert is_ignored("gcp.env")
    assert is_ignored("some/folder/gcp.env")


def test_runbook_example_and_config_files_are_not_ignored():
    assert not is_ignored("infra/setup.md")
    assert not is_ignored("gcp.example.env")
    assert not is_ignored("config/dev.env")
    assert not is_ignored("config/prod.env")


def test_digest_sender_secret_and_entry_address_files_are_ignored_anywhere():
    for name in ("api-secret-dev", "api-secret-prod", "entry-url-dev", "entry-url-prod"):
        assert is_ignored(name)
        assert is_ignored(f"some/folder/{name}")


def test_digest_sender_script_and_runbook_are_not_ignored():
    assert not is_ignored("scripts/send-link.sh")
    assert not is_ignored("infra/digest-sender.md")


def test_voice_compare_results_are_ignored_but_the_scripts_and_the_readme_are_not():
    assert is_ignored("scouting/voice-compare/results/")
    assert is_ignored("scouting/voice-compare/results/chirp3hd.mp3")
    assert is_ignored("scouting/voice-compare/results/usage/episodes.txt")
    assert is_ignored("scouting/voice-compare/results/compare.html")
    for name in ("README.md", "samples.py", "costs.py", "page.py", "sample-text.txt", "prompt-it.txt"):
        assert not is_ignored(f"scouting/voice-compare/{name}")


def test_the_local_file_of_prod_and_the_files_terraform_writes_are_ignored():
    for path in (
        "infra/terraform/prod/gcp.env",
        "infra/terraform/prod/.terraform/terraform.tfstate",
        "infra/terraform/prod/.terraform/providers/x",
        "infra/terraform/prod/terraform.tfstate",
        "infra/terraform/prod/terraform.tfstate.backup",
        "infra/terraform/prod/prod.tfplan",
    ):
        assert is_ignored(path), path


def test_the_terraform_code_its_template_and_its_lock_file_are_not_ignored():
    for path in (
        "infra/terraform/prod/gcp.example.env",
        "infra/terraform/prod/.terraform.lock.hcl",
        "infra/terraform/prod/main.tf",
        "infra/terraform/foundations/main.tf",
        "infra/terraform.md",
    ):
        assert not is_ignored(path), path

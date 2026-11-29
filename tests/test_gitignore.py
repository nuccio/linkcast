"""Checks that git ignores the local file of runbook values (``setup.sh``).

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


def test_runbook_and_example_file_are_not_ignored():
    assert not is_ignored("infra/setup.md")
    assert not is_ignored("infra/env.example.sh")


def test_digest_sender_secret_and_entry_address_files_are_ignored_anywhere():
    for name in ("api-secret-dev", "api-secret-prod", "entry-url-dev", "entry-url-prod"):
        assert is_ignored(name)
        assert is_ignored(f"some/folder/{name}")


def test_digest_sender_script_and_runbook_are_not_ignored():
    assert not is_ignored("scripts/send-link.sh")
    assert not is_ignored("infra/digest-sender.md")

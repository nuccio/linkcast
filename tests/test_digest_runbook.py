"""Checks on the runbook of the digest sender (``infra/digest-sender.md``).

The runbook is run by hand by the maintainer. These checks keep its links
working, the settings it relies on in place, and the repository free of
identifiers: no project id, service address or secret.
"""

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = REPO_ROOT / "infra" / "digest-sender.md"
SETTINGS = REPO_ROOT / ".claude" / "settings.json"


def text() -> str:
    return RUNBOOK.read_text(encoding="utf-8")


def test_settings_still_deny_reading_the_config_folder():
    settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
    assert "Read(~/.config/linkcast/**)" in settings["permissions"]["deny"]
    assert "Read(~/.config/linkcast/**)" in text()


def test_runbook_holds_no_identifier_or_secret():
    body = text()
    assert not re.search(r"https?://[^\s)`\"]*\.run\.app", body)
    assert not re.search(r"https?://[^\s)`\"]*cloudfunctions\.net", body)
    assert not re.search(r"projects/[a-z][a-z0-9-]{4,}", body)
    assert not re.search(r"\b[a-z][a-z0-9-]{4,28}[a-z0-9]\.iam\.gserviceaccount\.com", body)
    assert not re.search(r"[A-Za-z0-9_\-]{32,}", body)  # no long token-like value

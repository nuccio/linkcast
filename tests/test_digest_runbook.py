"""Checks on the runbook of the digest sender (``infra/digest-sender.md``).

The runbook is run by hand by the maintainer. These checks keep its steps
present and in order, its links working, the settings it relies on in place,
and the repository free of identifiers: no project id, service address or
secret.
"""

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = REPO_ROOT / "infra" / "digest-sender.md"
SETTINGS = REPO_ROOT / ".claude" / "settings.json"
SCRIPT = REPO_ROOT / "scripts" / "send-link.sh"

STEPS = [
    "Preconditions",
    "Secret file",
    "Entry address file",
    "Check",
    "Test call",
    "Scheduled task",
    "Accepted risk",
    "Rotation",
    "Removal",
]


def text() -> str:
    return RUNBOOK.read_text(encoding="utf-8")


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


def section(title: str) -> str:
    body = text()
    start = body.index(f"## Digest {STEPS.index(title) + 1}: {title}")
    following = re.search(r"^## ", body[start + 3 :], flags=re.MULTILINE)
    end = start + 3 + following.start() if following else len(body)
    return body[start:end]


def test_every_step_is_present_and_in_order():
    found = [h for h in headings(text()) if h.startswith("Digest ")]
    expected = [f"Digest {n}: {title}" for n, title in enumerate(STEPS, start=1)]
    assert found == expected


def test_secret_file_step_writes_without_printing_and_with_mode_600():
    step = section("Secret file")
    assert "umask 077 && mkdir -p ~/.config/linkcast" in step
    assert (
        'gcloud secrets versions access latest --secret="$API_SECRET_NAME" '
        '--project="$PROJECT_ID" > ~/.config/linkcast/api-secret-dev'
    ) in step
    assert "chmod 600 ~/.config/linkcast/api-secret-dev" in step


def test_entry_address_step_and_removal_and_check():
    assert (
        'gcloud run services describe linkcast-entry-dev --region="$REGION" '
        "--format='value(status.url)' > ~/.config/linkcast/entry-url-dev"
    ) in section("Entry address file")
    removal = section("Removal")
    assert (
        "rm ~/.config/linkcast/api-secret-dev ~/.config/linkcast/entry-url-dev"
        in removal
    )
    check = section("Check")
    assert "ls -l ~/.config/linkcast/" in check
    assert "-rw-------" in check
    assert "git -C ~/.config/linkcast rev-parse" in check


def test_test_call_runs_the_committed_script():
    assert "scripts/send-link.sh" in section("Test call")
    assert SCRIPT.exists()


def test_scheduled_task_text_forbids_editing_the_repository():
    step = section("Scheduled task")
    assert 'scripts/send-link.sh "<url>" "<brief>"' in step
    assert "Never edit, create, delete or commit any file" in step
    assert "never push" in step
    assert "Digest agenti AI (feriali)" in step


def test_accepted_risk_and_rotation_are_stated():
    assert "prompt injection" in section("Accepted risk")
    assert "daily limit of #14" in section("Accepted risk")
    assert "old value then gets `401`" in section("Rotation")


def test_settings_still_deny_reading_the_config_folder():
    settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
    assert "Read(~/.config/linkcast/**)" in settings["permissions"]["deny"]
    assert "Read(~/.config/linkcast/**)" in text()


def test_bash_blocks_use_only_known_variables_and_no_placeholders():
    blocks = re.findall(r"```bash\n(.*?)```", text(), flags=re.DOTALL)
    assert blocks
    for block in blocks:
        assert not re.search(r"<[A-Za-z_]+>", block), block
        used = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", block))
        assert used <= {"PROJECT_ID", "REGION", "API_SECRET_NAME"}, used


def test_runbook_holds_no_identifier_or_secret():
    body = text()
    assert not re.search(r"https?://[^\s)`\"]*\.run\.app", body)
    assert not re.search(r"https?://[^\s)`\"]*cloudfunctions\.net", body)
    assert not re.search(r"projects/[a-z][a-z0-9-]{4,}", body)
    assert not re.search(r"\b[a-z][a-z0-9-]{4,28}[a-z0-9]\.iam\.gserviceaccount\.com", body)
    assert not re.search(r"[A-Za-z0-9_\-]{32,}", body)  # no long token-like value


def test_internal_links_are_valid():
    body = text()
    anchors = {
        re.sub(r"[^\w\- ]", "", h.strip().lower()).replace(" ", "-")
        for h in headings(body)
    }
    for target in re.findall(r"\]\(([^)\s]+)\)", body):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        file_part, _, anchor = target.partition("#")
        if file_part:
            assert (RUNBOOK.parent / file_part).resolve().exists(), target
        elif anchor:
            assert anchor in anchors, target

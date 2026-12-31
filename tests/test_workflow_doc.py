"""Checks on the rules of the maintainer's agent sessions.

The rules live in ``docs/maintainer-agent-workflow.md``, are summarised in
``CLAUDE.md`` and, for what the project defends against, are in ``SECURITY.md``.
Each safety rule has one row for each file that states it, with a short phrase
of that statement. The other checks keep the workflow document short, its version
command right and ``.claude/settings.json`` in line with it. The links are
checked by ``test_markdown_links.py``.
"""

import json
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_DOC = REPO_ROOT / "docs" / "maintainer-agent-workflow.md"
CLAUDE_MD = REPO_ROOT / "CLAUDE.md"
SECURITY_MD = REPO_ROOT / "SECURITY.md"

MAX_LINES = 300

W, C, S = "docs/maintainer-agent-workflow.md", "CLAUDE.md", "SECURITY.md"

# (file, phrase, rule). A phrase occurs once in its file, so that removing the
# rule fails its row.
RULES = [
    # whose yes counts
    (W, 'Only a message the maintainer types in the chat of that session counts', 'whose-yes-counts'),
    (W, 'If the version differs, the changed text needs a new yes.', 'whose-yes-counts'),
    (C, "The maintainer's yes, typed in the chat of that session, approves it", 'whose-yes-counts'),
    (S, 'a written rule that GitHub cannot verify', 'whose-yes-counts'),
    # always stops
    (W, '**Always a stop**, even when the design names it', 'always-stops'),
    (W, 'an action on `prod`;', 'always-stops'),
    (W, 'reading or writing a secret, a token or a credential', 'always-stops'),
    (W, 'a change to IAM or IAP', 'always-stops'),
    (W, 'changing or deleting stored data, except the two actions that the table of [GCP access of the sessions](#gcp-access-of-the-sessions) allows with no stop: `linkcast-ctl verify --env dev`, for its own test user, and `linkcast-ctl settings set … --env dev`.', 'always-stops'),
    (W, '| hard stop (stored data), except through `linkcast-ctl verify --env dev` and `linkcast-ctl settings set … --env dev` |', 'always-stops'),
    (W, 'A design gives no new permission: the roles, the `deny` and the `ask` entries stay as they are.', 'always-stops'),
    (C, 'Always a stop, even when named: `prod`', 'always-stops'),
    (C, 'secrets and credentials, IAM and IAP, changing or deleting stored data (except the test user of `linkcast-ctl verify --env dev`, and `linkcast-ctl settings set … --env dev`).', 'always-stops'),
    # prod out of reach
    (W, '`prod` is out of reach', 'prod-out-of-reach'),
    (S, 'They never get access to the `prod` project', 'prod-out-of-reach'),
    # deploy for dev only
    (W, 'and no session runs it for `prod`', 'deploy-for-dev-only'),
    (W, 'reviewed code is the only code that runs with the runtime accounts', 'deploy-for-dev-only'),
    (C, 'A worker session runs it only for `dev`', 'deploy-for-dev-only'),
    (S, '`deploy.sh` gives `prod` only the code of `main`.', 'deploy-for-dev-only'),
    # no session merges
    (W, 'Only the maintainer approves and merges', 'no-session-merges'),
    (W, 'pushes to `main`, approves or merges a PR, uses `--admin`', 'no-session-merges'),
    (C, 'No session merges.', 'no-session-merges'),
    # issue first
    (W, 'never decides by itself that a change is small enough to skip the issue', 'issue-first'),
    (W, '"just do it" is not a waiver', 'issue-first'),
    (W, "A waived direct change never changes the agents' rules.", 'issue-first'),
    (C, 'never decides by itself that a change is small enough to skip the issue', 'issue-first'),
    (C, '"just do it" is not a waiver', 'issue-first'),
    (C, "A waived direct change never changes the agents' rules: those always start from an issue.", 'issue-first'),
    # verify deletes only its test user
    (W, 'It deletes only a user with the mark `test_user`.', 'verify-deletes-only-its-test-user'),
    (W, 'A session never sets that mark', 'verify-deletes-only-its-test-user'),
    (C, 'which deletes only its own marked test user', 'verify-deletes-only-its-test-user'),
    (S, 'It refuses a user without the mark.', 'verify-deletes-only-its-test-user'),
    # speech to text only through verify
    (W, 'A session calls Speech-to-Text in no other way.', 'speech-to-text-only-through-verify'),
    (S, 'send any audio to Speech-to-Text, which costs money', 'speech-to-text-only-through-verify'),
    # reset is a stop
    (W, 'hard stop (drops stored data); under `ask`', 'reset-is-a-stop'),
    # setup sh and gcp env never read
    (W, 'sessions never read or write `setup.sh` (nor `gcp.env`', 'setup-sh-and-gcp-env-never-read'),
    (C, '(nor `gcp.env`, the file that replaced it); the scripts', 'setup-sh-and-gcp-env-never-read'),
    (C, '(nor `gcp.env`, the file that replaced it). SSH', 'setup-sh-and-gcp-env-never-read'),
    (S, 'the local `gcp.env` files of `dev` and of `prod`', 'setup-sh-and-gcp-env-never-read'),
    (S, 'the old `setup.sh`', 'setup-sh-and-gcp-env-never-read'),
    # the owners logins out of reach
    (W, '**No `gh` login for the owner on this macOS user.**', 'the-owners-logins-out-of-reach'),
    (W, '**No lasting Google Cloud login in the default configuration', 'the-owners-logins-out-of-reach'),
    (W, '[ -z "$AGENT_ROLE" ] && export CLOUDSDK_CONFIG=', 'the-owners-logins-out-of-reach'),
    (W, 'so the owner creates no application default credentials', 'the-owners-logins-out-of-reach'),
    (W, 'never log in or out', 'the-owners-logins-out-of-reach'),
    (C, "SSH and the owner's credentials are never used.", 'the-owners-logins-out-of-reach'),
    (S, 'No lasting Google Cloud login of the owner in reach of a session', 'the-owners-logins-out-of-reach'),
    (S, 'can only impersonate `AGENT_SA`', 'the-owners-logins-out-of-reach'),
    # scopes of the token
    (W, 'scopes `repo` and `read:org`', 'scopes-of-the-token'),
    (W, 'The token has no `workflow` scope', 'scopes-of-the-token'),
    # identity and starting commit
    (W, 'It must print `$AGENT_GH_LOGIN`', 'identity-and-starting-commit'),
    (W, 'has no role: it does not push, approve or merge', 'identity-and-starting-commit'),
    (W, '`git fetch origin && git merge-base --is-ancestor origin/main HEAD` must succeed', 'identity-and-starting-commit'),
    (C, 'the session has no role and does not push, approve or merge', 'identity-and-starting-commit'),
    (C, '`HEAD` must also hold the latest `origin/main`', 'identity-and-starting-commit'),
    # permissions of the sessions
    (W, 'Sessions never install, enable or update plugins.', 'permissions-of-the-sessions'),
    # empty bypass list
    (W, 'the **Bypass list** is empty for all three', 'empty-bypass-list'),
    # protected deploy scripts
    (W, '`deploy.sh`, `tests/test_deploy.py`, `terraform.sh`', 'protected-deploy-scripts'),
    # security check on every change
    (W, 'the session starts a fresh subagent that did not write the change', 'security-check-on-every-change'),
    (W, 'does the security check as well', 'security-check-on-every-change'),
    (C, 'a session or subagent that did not write the change reads the whole diff', 'security-check-on-every-change'),
    # review on opus
    (W, "The reviewer runs on Opus when the PR changes the agents' rules", 'review-on-opus'),
    (W, "a script that runs with the maintainer's credentials", 'review-on-opus'),
    (W, 'code that makes network requests to addresses', 'review-on-opus'),
    (W, 'the handling of the API secret, the feed token, IAM roles or identities', 'review-on-opus'),
    (C, "script that runs with the maintainer's credentials", 'review-on-opus'),
    (C, 'code that makes network requests to addresses', 'review-on-opus'),
    (C, 'handling of the API secret, the feed token, IAM roles or identities', 'review-on-opus'),
    (C, 'touches no sentence that states a rule, is not a change to the rules', 'review-on-opus'),
    # threat model
    (W, 'Findings that rely on hostile processes', 'threat-model'),
    (S, "hostile processes of the maintainer's own macOS user", 'threat-model'),
    (S, 'are not blocking', 'threat-model'),
]


@pytest.mark.parametrize("name, phrase, rule", RULES, ids=[f"{rule}-{name}-{number}" for number, (name, _, rule) in enumerate(RULES)])
def test_the_rule_is_stated(name, phrase, rule):
    assert phrase in (REPO_ROOT / name).read_text(encoding="utf-8"), f"{name} does not state the rule {rule}"


def test_workflow_doc_is_short():
    lines = WORKFLOW_DOC.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= MAX_LINES, f"{len(lines)} lines, at most {MAX_LINES}"


def approval(text: str) -> str:
    """Return the Approval rule, with its command."""
    return text.split("- **Approval.**", 1)[1].split("\n- **Merging.**", 1)[0]


def test_the_version_command_ignores_ticked_boxes_and_sees_changed_words():
    command = approval(WORKFLOW_DOC.read_text(encoding="utf-8")).split("```bash\n", 1)[1].split("```", 1)[0].strip()
    read = "gh issue view <N> --json title,body --jq '.title, .body'"
    assert command.startswith(read)

    def version(body: str) -> str:
        run = subprocess.run(
            ["bash", "-c", command.replace(read, "cat", 1)],
            input=body.encode(), capture_output=True, check=True,
        )
        return run.stdout.decode().strip()

    body = "Title\n- [ ] At most 5 rounds.\n"
    assert re.fullmatch(r"[0-9a-f]{12}", version(body))
    assert version(body) == version("Title\r\n- [x] At most 5 rounds.\r\n")
    assert version(body) == version("Title\n- [X] At most 5 rounds.\n")
    assert version(body) != version("Title\n- [ ] At most 6 rounds.\n")


def test_settings_keep_ask_on_gh_api_writes_and_have_no_allow():
    settings = json.loads(
        (REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8")
    )
    permissions = settings["permissions"]
    assert "allow" not in permissions or not permissions["allow"]
    for entry in ("Bash(gh api -X*)", "Bash(gh api graphql*)"):
        assert entry in permissions["ask"]


def test_settings_deny_the_agents_configuration_and_ask_before_reset():
    settings = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert "Read(~/.config/gcloud-agents/**)" in settings["permissions"]["deny"]
    assert "Bash(*linkcast-ctl.sh reset*)" in settings["permissions"]["ask"]
    assert not [entry for entry in settings["permissions"]["deny"] if "deploy.sh" in entry]


def test_agents_rules_do_not_name_pipeline_services():
    """The agents' rules do not name the services the pipeline calls (#183)."""
    claude_intro = CLAUDE_MD.read_text().split("\n## ", 1)[0]
    texts = {
        "SECURITY.md": (REPO_ROOT / "SECURITY.md").read_text(),
        "CONTRIBUTING.md": (REPO_ROOT / "CONTRIBUTING.md").read_text(),
        "docs/maintainer-agent-workflow.md": WORKFLOW_DOC.read_text(),
        "CLAUDE.md introduction": claude_intro,
    }
    services = ("Text-to-Speech", "Vertex AI", "Gemini")
    for name, text in texts.items():
        for service in services:
            assert service not in text, f"{name} names {service}"

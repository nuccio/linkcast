"""Checks on the maintainer's agent workflow document.

The rules of the agent sessions live in ``docs/maintainer-agent-workflow.md``
and are summarised in ``CLAUDE.md``. These checks keep the internal links of
the document working, the rules on issues that declare no design and on
issues as the complete input present in both files, the model profiles of
the session models in both files, and the rules that keep routine GitHub
steps free of permission prompts in the document.
"""

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_DOC = REPO_ROOT / "docs" / "maintainer-agent-workflow.md"
CLAUDE_MD = REPO_ROOT / "CLAUDE.md"

NO_DESIGN_HEADING = "Issues that declare no design"


def github_anchor(heading: str) -> str:
    """Return the anchor GitHub generates for a Markdown heading."""
    text = heading.strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def headings(markdown: str) -> list[str]:
    """Return the text of every heading outside fenced code blocks."""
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


def test_github_anchor_matches_github_rules():
    assert github_anchor("Waiting for CI") == "waiting-for-ci"
    assert github_anchor("Issues that declare no design") == (
        "issues-that-declare-no-design"
    )
    assert github_anchor("Decision: full autonomy inside the scope") == (
        "decision-full-autonomy-inside-the-scope"
    )


def test_internal_links_of_the_workflow_doc_resolve():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    anchors = {github_anchor(heading) for heading in headings(text)}
    links = set(re.findall(r"\]\(#([^)]+)\)", text))
    assert links, "the workflow document is expected to link its own sections"
    missing = sorted(link for link in links if link not in anchors)
    assert not missing, f"links to sections that do not exist: {missing}"


def test_workflow_doc_defines_issues_that_declare_no_design():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    assert NO_DESIGN_HEADING in headings(text)
    section = text.split(f"### {NO_DESIGN_HEADING}", 1)[1].split("\n## ", 1)[0]
    for required in (
        "no protected area",
        "single implementation step",
        "small-issue path",
        "`approved` label",
        "hard stop",
        "voids it",
    ):
        assert required in section, f"the section does not mention {required!r}"


def test_claude_md_points_to_the_no_design_rule():
    text = CLAUDE_MD.read_text(encoding="utf-8")
    assert "declare that no design is needed" in text
    assert f'"{NO_DESIGN_HEADING}"' in text


def section(text: str, heading: str) -> str:
    """Return the body of a ``###`` section, up to the next heading of level 2 or 3."""
    body = text.split(f"### {heading}\n", 1)[1]
    return re.split(r"\n#{2,3} ", body, maxsplit=1)[0]


def test_routine_github_steps_use_gh_subcommands():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    assert "GitHub commands" in headings(text)
    commands = section(text, "GitHub commands")
    for required in (
        "gh issue create --parent",
        "gh issue comment",
        "gh issue edit <N> --add-label",
        "gh issue edit <N> --remove-label",
        "gh pr create",
        "gh pr edit",
        "gh pr comment",
        "gh pr review",
        "gh pr merge",
        "never a write form of `gh api`",
        "No `allow` entry",
        "read:org",
    ):
        assert required in commands, f"the section does not mention {required!r}"


def test_approval_check_names_its_one_expected_prompt():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    check = section(text, "Checking an approval")
    assert "gh issue view <N> --json updatedAt" in check
    assert "lastEditedAt" in check
    assert "one expected permission prompt" in check


def test_both_role_tokens_have_read_org():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    token_step = next(
        line for line in text.splitlines()
        if line.startswith("2. Create a classic personal access token")
    )
    assert "`read:org` on both" in token_step
    assert "ok token has read:org" in text


def test_final_report_lists_every_permission_prompt():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    assert "Each permission prompt is listed on its own" in text
    assert "known gap" in text
    assert "Starting a worker" in headings(text)


def test_settings_keep_ask_on_gh_api_writes_and_have_no_allow():
    settings = json.loads(
        (REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8")
    )
    permissions = settings["permissions"]
    assert "allow" not in permissions or not permissions["allow"]
    for entry in ("Bash(gh api -X*)", "Bash(gh api graphql*)"):
        assert entry in permissions["ask"]


COMPLETE_INPUT_HEADING = "Issues are the complete input"


def test_workflow_doc_defines_issues_as_the_complete_input():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    assert COMPLETE_INPUT_HEADING in headings(text)
    rule = section(text, COMPLETE_INPUT_HEADING)
    for required in (
        "never open the maintainer's concept document",
        "do not ask about it and do not look it up",
        "Referenced decisions to confirm",
        "what the design assumed",
        "does not list there",
        "hard stop",
    ):
        assert required in rule, f"the section does not mention {required!r}"


def test_claude_md_points_to_the_complete_input_rule():
    text = CLAUDE_MD.read_text(encoding="utf-8")
    assert "Referenced decisions to confirm" in text
    assert f'"{COMPLETE_INPUT_HEADING}"' in text


def test_workflow_is_in_force_in_both_files():
    for path in (WORKFLOW_DOC, CLAUDE_MD):
        text = path.read_text(encoding="utf-8")
        assert "**Status: in force since 2026-11-22**" in text, path.name
        assert "not in force" not in text, path.name


MODELS_HEADING = "Session models"
OPUS_PROFILE_HEADING = "Issues that declare the Opus profile"
OPUS_DECLARATION = "This issue uses the Opus profile."


def profile_table(markdown: str) -> dict[str, tuple[str, str]]:
    """Return the rows of the profiles table: first cell to (default, Opus)."""
    rows = {}
    for line in section(markdown, MODELS_HEADING).splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 3:
            rows[cells[0]] = (cells[1], cells[2])
    return rows


def test_session_models_table_has_two_profiles():
    rows = profile_table(WORKFLOW_DOC.read_text(encoding="utf-8"))
    assert rows["Session"] == ("Default profile", "Opus profile")

    def row(prefix: str) -> tuple[str, str]:
        found = [cells for name, cells in rows.items() if name.startswith(prefix)]
        assert len(found) == 1, f"expected one row starting with {prefix!r}"
        return found[0]

    assert row("Coordinator") == ("Opus", "Opus")
    for prefix in ("Worker for the design", "Security check", "Reviewer"):
        assert row(prefix) == ("Sonnet", "Opus"), prefix
    assert row("Every other worker") == ("Sonnet", "Sonnet")
    default_opus = [name for name, cells in rows.items() if cells[0] == "Opus"]
    assert len(default_opus) == 1 and default_opus[0].startswith("Coordinator")


def test_session_models_define_triggers_and_switch():
    models = section(WORKFLOW_DOC.read_text(encoding="utf-8"), MODELS_HEADING)
    for required in (
        "`agent-workflow` label",
        OPUS_DECLARATION,
        "second-group",
        "before it starts the first worker",
        "not redone",
        "recorded decision",
    ):
        assert required in models, f"the section does not mention {required!r}"


def test_workflow_doc_defines_issues_that_declare_the_opus_profile():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    assert OPUS_PROFILE_HEADING in headings(text)
    declaration = section(text, OPUS_PROFILE_HEADING)
    for required in (OPUS_DECLARATION, "`approved` label", "voids it"):
        assert required in declaration, f"the section does not mention {required!r}"


def test_no_leftover_single_model_wording():
    workflow = WORKFLOW_DOC.read_text(encoding="utf-8")
    claude = CLAUDE_MD.read_text(encoding="utf-8")
    for phrase in (
        "It always runs on Opus",
        "no fallback to Sonnet",
        "on Opus, before the maintainer is asked",
        "started with the `opus` model",
        "they run on Opus",
    ):
        assert phrase not in workflow, f"leftover wording: {phrase!r}"
    assert "the design worker, the security check and the reviewers run on Opus" not in claude
    covered = section(workflow, MODELS_HEADING) + section(workflow, OPUS_PROFILE_HEADING)
    for line in workflow.splitlines():
        if "Opus" in line and line not in covered:
            assert "profile" in line or "coordinator" in line, (
                f"a line names Opus without a profile or the coordinator: {line[:80]!r}"
            )


def test_claude_md_summarises_the_model_profiles():
    text = CLAUDE_MD.read_text(encoding="utf-8")
    for required in (
        "only the coordinator runs on Opus",
        "Opus profile",
        OPUS_DECLARATION,
        "`agent-workflow` label",
        "second-group protected path",
        f'"{MODELS_HEADING}"',
    ):
        assert required in text, f"CLAUDE.md does not mention {required!r}"


DEPLOY_RULE = (
    "sessions never run `gcp-deploy.sh`, in any form and in any terminal, "
    "and never read or write `setup.sh`"
)


def test_sessions_never_run_the_deploy_script_in_both_files():
    for path in (WORKFLOW_DOC, CLAUDE_MD):
        text = path.read_text(encoding="utf-8")
        assert DEPLOY_RULE in text, f"{path.name} does not state the deploy rule"


def test_owners_setup_allows_only_a_manual_login_around_the_deploy():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    step = next(
        line for line in text.splitlines()
        if line.startswith("6. **No lasting Google Cloud login")
    )
    for required in (
        "No lasting Google Cloud login",
        "`gcloud auth login` by hand",
        "`gcloud auth revoke --all` by hand",
        "also when the run fails",
        "never logs in or out",
        "Application default credentials are never created",
        "when no session is working",
    ):
        assert required in step, f"point 6 does not mention {required!r}"


def test_check_after_setup_notes_the_login_during_a_deploy():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    notes = section(text, "Check after setup")
    assert "gcloud auth list --format='value(account)'" in notes
    assert "before `gcloud auth revoke --all`" in notes
    assert "prints `FAIL`: revoke, then run the block again" in notes


def test_deploy_script_paths_are_protected_paths():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    paths = text.split("## Protected paths", 1)[1].split("Second group", 1)[0]
    assert "`gcp-deploy.sh`, `tests/test_gcp_deploy.py`" in paths


def test_security_md_row_names_the_manual_login():
    text = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "No lasting Google Cloud login" in text
    assert "`gcp-deploy.sh`" in text

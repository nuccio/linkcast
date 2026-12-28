"""Checks on the maintainer's agent workflow document.

The rules of the agent sessions live in ``docs/maintainer-agent-workflow.md``
and are summarised in ``CLAUDE.md``. These checks keep the internal links of
the document working, keep it short, and keep the default path, the cost
estimate and stop, the scouting rule, the Opus rule and the issues-as-the-
complete-input rule, the lite path and the documentation search in it and in
``CLAUDE.md``, with the threat model in ``SECURITY.md``.
"""

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_DOC = REPO_ROOT / "docs" / "maintainer-agent-workflow.md"
CLAUDE_MD = REPO_ROOT / "CLAUDE.md"

MAX_LINES = 300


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
    assert github_anchor("Approvals, merges and stops") == (
        "approvals-merges-and-stops"
    )
    assert github_anchor("The owner's own set-up") == "the-owners-own-set-up"


def test_internal_links_of_the_workflow_doc_resolve():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    anchors = {github_anchor(heading) for heading in headings(text)}
    links = set(re.findall(r"\]\(#([^)]+)\)", text))
    assert links, "the workflow document is expected to link its own sections"
    missing = sorted(link for link in links if link not in anchors)
    assert not missing, f"links to sections that do not exist: {missing}"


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


def test_approval_check_has_no_graphql_step():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    assert "lastEditedAt" not in text
    assert "gh api graphql" not in text
    assert "with no GraphQL and so no permission prompt" in text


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
    assert "every permission prompt seen" in text
    assert "Interruptions" in text


def test_settings_keep_ask_on_gh_api_writes_and_have_no_allow():
    settings = json.loads(
        (REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8")
    )
    permissions = settings["permissions"]
    assert "allow" not in permissions or not permissions["allow"]
    for entry in ("Bash(gh api -X*)", "Bash(gh api graphql*)"):
        assert entry in permissions["ask"]


COMPLETE_INPUT = "Issues are the complete input"


def test_workflow_doc_defines_issues_as_the_complete_input():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    assert COMPLETE_INPUT in text
    for required in (
        "never open the maintainer's concept document",
        "do not ask about it and do not look it up",
        "Referenced decisions to confirm",
        "what the design assumed",
        "hard stop",
    ):
        assert required in text, f"the document does not mention {required!r}"


def test_claude_md_points_to_the_complete_input_rule():
    text = CLAUDE_MD.read_text(encoding="utf-8")
    assert "Referenced decisions to confirm" in text
    assert "complete input" in text


def test_workflow_is_in_force_in_both_files():
    for path in (WORKFLOW_DOC, CLAUDE_MD):
        text = path.read_text(encoding="utf-8")
        assert "**Status: in force since 2026-11-22**" in text, path.name
        assert "not in force" not in text, path.name


def test_workflow_doc_is_short():
    lines = WORKFLOW_DOC.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= MAX_LINES, f"{len(lines)} lines, at most {MAX_LINES}"


def test_workflow_doc_has_the_default_path_and_the_cost_rules():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    for heading in ("Paths", "Cost", "Checks"):
        assert heading in headings(text)
    for required in (
        "**Default path.**",
        "one PR to `main`",
        "**Estimate.**",
        "**Cost stop.**",
        "compares the estimate with what was used",
        "**Real run.**",
        "`investigation`",
        "`scouting/<N>-<topic>`",
        "carries out the security check as well",
        "Review: PASS",
        "Security: PASS",
        "Only for parts that are independent in content",
    ):
        assert required in text, f"the document does not mention {required!r}"


def test_opus_is_only_for_the_coordinator_and_rules_changes():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    models = text.split("- **Models.**", 1)[1].split("\n\n", 1)[0]
    for required in (
        "The coordinator runs on Opus",
        "Every other session runs on Sonnet",
        "change to the agents' rules",
        "loosens `.claude/settings.json`",
        "Implementation workers always run on Sonnet",
    ):
        assert required in models, f"the Models rule does not mention {required!r}"
    for gone in ("Opus profile", "default profile", "agent-workflow` label"):
        assert gone not in text, f"leftover wording: {gone!r}"


def test_removed_rules_are_gone():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    for gone in (
        "declare no design",
        "small-issue path",
        "This issue uses the Opus profile",
        "`[#N docs]",
        "`[#N memory]",
        "remerge-diff",
    ):
        assert gone not in text, f"leftover wording: {gone!r}"


def test_claude_md_summarises_the_new_rules():
    text = CLAUDE_MD.read_text(encoding="utf-8")
    for required in (
        "Default path: one worker, one PR to `main`",
        "the cost stop",
        "Opus only for the coordinator",
        "`investigation` label",
        "Threat model of the agent sessions",
    ):
        assert required in text, f"CLAUDE.md does not mention {required!r}"
    assert "Opus profile" not in text
    assert "declare that no design is needed" not in text


def test_security_md_has_the_threat_model():
    text = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "## Threat model of the agent sessions" in text
    assert "hostile processes of the maintainer's own macOS user" in text
    assert "Out of scope" in text
    assert "not blocking" in text


# Since #233 a worker runs the deploy scripts for dev only, in agents' mode.
DEPLOY_RULES = {
    "maintainer-agent-workflow.md": (
        "workers run the deploy scripts only as [GCP access of the sessions](#gcp-access-of-the-sessions) allows "
        "and no session runs them for `prod`, and sessions never read or write `setup.sh`"
    ),
    "CLAUDE.md": (
        "A worker session runs them only for `dev`, in agents' mode, from `origin/main` or, with `--branch`, from the "
        "branch of a reviewed PR. Rule: sessions never read or write `setup.sh`"
    ),
}


def test_sessions_run_the_deploy_scripts_for_dev_only_in_both_files():
    for path in (WORKFLOW_DOC, CLAUDE_MD):
        text = path.read_text(encoding="utf-8")
        assert DEPLOY_RULES[path.name] in text, f"{path.name} does not state the deploy rule"
        assert "never run `gcp-deploy.sh`" not in text and "never run `pipeline-deploy.sh`" not in text
        # The rule covers gcp.env, which replaced setup.sh (#179), and keeps covering setup.sh.
        assert "`gcp.env`" in text, f"{path.name} does not name gcp.env"


def test_security_md_covers_gcp_env_and_the_old_setup_sh():
    text = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "`gcp.env`" in text and "`setup.sh`" in text


def test_owners_setup_keeps_the_gcloud_login_in_a_separate_directory():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    step = text.split("6. **No lasting Google Cloud login", 1)[1].split("\n7.", 1)[0]
    step = step.split("\n\nWhat the owner keeps", 1)[0]
    for required in (
        "`CLOUDSDK_CONFIG`",
        '[ -z "$AGENT_ROLE" ] && export CLOUDSDK_CONFIG=',
        "`pipeline-deploy.sh`",
        "never log in or out",
        "In the owner's terminal `linkcast-ctl` uses that same `gcloud` login, so the owner creates no application default credentials.",
    ):
        assert required in step, f"point 6 does not mention {required!r}"
    assert "gcloud auth revoke --all" not in step


def test_check_after_setup_keeps_the_google_cloud_line():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    notes = section(text, "Check after setup")
    assert "gcloud auth list --format='value(account)'" in notes
    assert "gcloud auth revoke --all" not in notes
    assert '"$HOME/.config/gcloud/application_default_credentials.json"' in notes
    assert "${CLOUDSDK_CONFIG:-" not in notes


def test_deploy_script_paths_are_protected_paths():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    paths = text.split("## Protected paths", 1)[1].split("Second group", 1)[0]
    assert "`gcp-deploy.sh`, `tests/test_gcp_deploy.py`, `pipeline-deploy.sh`" in paths


def test_security_md_row_names_the_separate_login():
    text = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "No lasting Google Cloud login of the owner in reach of a session" in text
    assert "`~/.config/gcloud-agents`" in text and "`~/.config/gcloud-owner`" in text
    assert "can only impersonate `AGENT_SA`" in text


def test_workflow_doc_has_the_lite_path():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    lite = text.split("- **Lite path.**", 1)[1].split("\n- **", 1)[0]
    for required in (
        "`lite` label, added by the repository owner",
        "skips the coordinator",
        "every other issue keeps the paths above",
        "checks at the start that it runs on Sonnet",
        "Superpowers",
        "the plan names the files and the [protected areas]",
        "by the repository owner's account",
        "replaces the `approved` label",
        "a fresh subagent that did not write the change",
        "the two exceptions to the rule that the coordinator starts the reviewer",
        "one PR to `main`",
        "the owner approves and merges it as any PR to `main`",
        "this document wins",
        "never deletes a branch",
        "lists every permission prompt seen",
        "hard stops",
        "only after the maintainer's go-ahead",
        "never changes the agents' rules",
        "`Layout` and `Commands`",
        "never touching a sentence that states a rule",
        "its review runs on Sonnet",
        "a later change to the plan needs a new go-ahead",
        "every hard stop met",
        "auto-update off, after reading its hooks",
        "never in `.claude/settings.json`",
        "Sessions never install, enable or update plugins",
    ):
        assert required in lite, f"the lite path does not mention {required!r}"
    for gone in (
        "never merged into `main`",
        "a worktree of `trial/123-lite`",
        "PR to `trial/123-lite`",
        "the one exception",
    ):
        assert gone not in lite, f"leftover trial wording: {gone!r}"


def test_both_files_state_the_issue_first_rule():
    workflow = WORKFLOW_DOC.read_text(encoding="utf-8")
    for name, text in (("CLAUDE.md", CLAUDE_MD.read_text(encoding="utf-8")), ("workflow document", workflow)):
        for required in (
            "never decides by itself that a change is small enough to skip the issue",
            "explicitly says, for that change, that no issue is needed",
            "`direct/<topic>`",
            "`[direct] …`",
            "in a comment by the repository owner's account; a general \"go ahead\" or \"just do it\" is not a waiver",
            "A waived direct change never changes the agents' rules",
            "a worker session whose identity check passes opens one PR to `main`",
        ):
            assert required in text, f"{name} does not state {required!r}"
        assert "a session without a role writes the change for the maintainer to apply" in text.lower(), name
    lite = workflow.split("- **Lite path.**", 1)[1].split("\n- **", 1)[0]
    assert "never starts work that no issue covers" in lite
    assert "the two exceptions, the lite path and a waived direct change" in workflow
    assert "This prevails over any Superpowers skill that would start the work sooner" in CLAUDE_MD.read_text(encoding="utf-8")
    assert "a coordinator does not author a waived direct change" in workflow
    assert "(for a waived direct change, its PR description names it)" in workflow


def test_rulesets_keep_an_empty_bypass_list():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    assert "the **Bypass list** is empty for all three" in section(text, "Rulesets")


def test_claude_md_summarises_the_lite_path():
    text = CLAUDE_MD.read_text(encoding="utf-8")
    for required in (
        "Lite path: an issue with the `lite` label",
        "Superpowers",
        "the one PR goes to `main`, merged by the owner",
        "a lite session never changes the agents' rules",
    ):
        assert required in text, f"CLAUDE.md does not mention {required!r}"
    assert "trial/123-lite" not in text


def test_models_rule_names_the_lite_claude_md_exception():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    models = text.split("- **Models.**", 1)[1].split("\n\n", 1)[0]
    assert "A lite PR whose only change to `CLAUDE.md` is in its `Layout` and `Commands` sections" in models
    assert "is reviewed on Sonnet" in models


def test_both_files_state_the_ci_only_fix_case():
    for path in (WORKFLOW_DOC, CLAUDE_MD):
        text = path.read_text(encoding="utf-8")
        for required in (
            "needs only the required CI checks",
            "behaviour",
            "PR description",
            "when in doubt, the reviewer runs",
            "the worker of a CI-only fix, which runs on Opus",
        ):
            assert required in text, f"{path.name} does not mention {required!r}"
    assert "never by the author of the fix" in CLAUDE_MD.read_text(encoding="utf-8")
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    check = text.split("- **One check per PR.**", 1)[1].split("\n- ", 1)[0]
    assert "**Exception: CI only.**" in check
    assert (
        "the agents' rules (`CLAUDE.md`, `SECURITY.md`, `CONTRIBUTING.md`, "
        "`docs/maintainer-agent-workflow.md`, `.claude/`, `.github/`)"
    ) in check
    assert "`Check: CI only (behaviour-neutral fix of reviewed work: syntax)`" in check
    assert "or the PR is a CI-only fix under [Checks](#checks)" in text


def test_both_files_state_the_documentation_search():
    """Every change searches for the documents and diagrams that describe it (#250)."""
    workflow = WORKFLOW_DOC.read_text(encoding="utf-8")
    rules = {
        "Design": (
            "Every design, whatever its issue says, has a **Documentation** section: the designer searches the "
            "repository for every document and diagram that describes what the change touches (services, senders, "
            "stored data, permissions, configuration, commands), and lists each one with what changes in it, and "
            "the terms searched.",
        ),
        "Default path": (
            "With no design, the worker does the search of the **Documentation** section and writes it in the PR "
            "description. A list in an issue or a design is a minimum: the worker adds what it finds.",
            "the lite path and a waived direct change",
        ),
        "One check per PR": (
            "The reviewer repeats that search on `main`, not only on the diff: a document or diagram left out of "
            "date is a blocking finding.",
            "A PR with CI only has no reviewer: the worker's search is enough",
        ),
    }
    for name, texts in rules.items():
        paragraph = workflow.split(f"- **{name}.**", 1)[1].split("\n", 1)[0]
        for required in texts:
            assert required in paragraph, f"the {name} paragraph does not state {required!r}"
    claude = CLAUDE_MD.read_text(encoding="utf-8")
    bullet = claude.split("- **Consistent project memory and documentation**", 1)[1].split("\n", 1)[0]
    for required in ("every document and diagram", "the reviewer repeats the search", "`docs/maintainer-agent-workflow.md`"):
        assert required in bullet, f"CLAUDE.md does not state {required!r}"


def test_agents_rules_do_not_name_pipeline_services():
    """The agents' rules do not name the services the pipeline calls (#183)."""
    claude_intro = CLAUDE_MD.read_text().split("\n## ", 1)[0]
    texts = {
        "SECURITY.md": (REPO_ROOT / "SECURITY.md").read_text(),
        "CONTRIBUTING.md": (REPO_ROOT / "CONTRIBUTING.md").read_text(),
        "docs/maintainer-agent-workflow.md": WORKFLOW_DOC.read_text(),
        "CLAUDE.md introduction": claude_intro,
    }
    services = ("Cloud Translation", "Text-to-Speech", "Vertex AI", "Gemini")
    for name, text in texts.items():
        for service in services:
            assert service not in text, f"{name} names {service}"


def test_workflow_doc_has_the_gcp_access_section_after_the_protected_paths():
    text = WORKFLOW_DOC.read_text(encoding="utf-8")
    names = headings(text)
    assert names.index("GCP access of the sessions") == names.index("Protected paths") + 1
    section = text.split("## GCP access of the sessions", 1)[1].split("\n## ", 1)[0]
    for required in (
        "[infra/agents-access.md](../infra/agents-access.md)",
        "`linkcast-ctl reset …` (any part, `--dry-run` included) | hard stop (drops stored data); under `ask`",
        "only a clean checkout at `origin/main`",
        "`prod` is out of reach",
        "disabling `AGENT_SA`",
    ):
        assert required in section, required
    # The permission entries follow the section.
    settings = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert "Read(~/.config/gcloud-agents/**)" in settings["permissions"]["deny"]
    assert "Bash(*linkcast-ctl.sh reset*)" in settings["permissions"]["ask"]
    assert not [entry for entry in settings["permissions"]["deny"] if "gcp-deploy.sh" in entry]


def test_both_files_state_the_verify_rules():
    """A session may delete stored data only of the marked test user, through ``linkcast-ctl verify`` (#278)."""
    workflow = WORKFLOW_DOC.read_text(encoding="utf-8")
    for required in (
        "anything stored about the user (except the test user of `linkcast-ctl verify --env dev`);",
        "except what `linkcast-ctl verify --env dev` deletes of its own test user;",
        "| hard stop (stored data), except through `linkcast-ctl verify --env dev` |",
        "| `linkcast-ctl status`, `start`, `stop`, `settings show`, `watch`, `verify`, all with `--env dev` | no stop.",
        "It deletes only a user with the mark `test_user`. A session never sets that mark or deletes that data in another way |",
        "a worker runs `linkcast-ctl verify --env dev` once and reports its lines. A `FAILED` line is an error found by the real run.",
    ):
        assert required in workflow, f"the document does not state {required!r}"
    claude = CLAUDE_MD.read_text(encoding="utf-8")
    for required in (
        "run `linkcast-ctl verify --env dev`, which deletes only its own marked test user",
        "(except the test user of `linkcast-ctl verify --env dev`)",
        "a worker runs `linkcast-ctl verify --env dev` once.",
    ):
        assert required in claude, f"CLAUDE.md does not state {required!r}"


def test_the_rules_say_what_verify_sends_to_speech_to_text():
    """``verify`` also sends two pieces of its episode to Speech-to-Text (#324)."""
    workflow = WORKFLOW_DOC.read_text(encoding="utf-8")
    for required in (
        "sends one article within the daily limit, sends the first and the last 10 seconds of its episode to "
        "Speech-to-Text, and deletes that user and what they produced. A session calls Speech-to-Text in no other way.",
        "start workflow executions outside the daily episode limit; send any audio to Speech-to-Text, which costs money;",
    ):
        assert required in workflow, f"the document does not state {required!r}"
    security = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "start executions outside the daily limit; send any audio to Speech-to-Text, which costs money;" in security
    claude = CLAUDE_MD.read_text(encoding="utf-8")
    assert (
        "`verify.py` (#278: `linkcast-ctl verify --env dev`, the check of `dev` with a marked test user that it "
        "removes; #324: it also compares the start and the end of the audio with the transcript, through "
        "Speech-to-Text)"
    ) in claude


def test_the_three_files_state_the_rules_for_a_branch_in_dev():
    """A worker may deploy the branch of a reviewed PR to ``dev`` before the merge (#327)."""
    workflow = WORKFLOW_DOC.read_text(encoding="utf-8")
    diagram = workflow.split("```mermaid", 1)[1].split("```", 1)[0]
    assert 'R -- "optional: branch deployed to dev and verified" --> M{Maintainer approves and merges?}' in diagram
    real_run = workflow.split("- **Real run.**", 1)[1].split("\n", 1)[0]
    for required in (
        "**Branch in `dev`:** that deploy and that run can come before the merge; it is possible, not mandatory.",
        "only when the reviewer's comment on the head commit says `Review: PASS`, `Security: PASS` and "
        "`Branch deploy: yes`, the required checks are green, and `dev` runs no other unmerged branch.",
        "A `FAILED` line goes back to a fix and a new review.",
        "the worker compares the git tree of `main` with the tested one",
        "After a rejected or abandoned PR, `main` is deployed and verified at once; the data written meanwhile stays.",
        "[infra/agents-access.md](../infra/agents-access.md#deploying-a-branch)",
    ):
        assert required in real_run, f"the Real run paragraph does not state {required!r}"
    check = workflow.split("- **One check per PR.**", 1)[1].split("\n", 1)[0]
    assert (
        "and what was checked. When the coordinator plans to deploy the branch to `dev` before the merge, the comment "
        "has a third line, `Branch deploy: yes` or `Branch deploy: no` with the reason. It is `no` when the PR changes "
        "a deploy script, IAM, the account a service runs as, the daily episode limit, the shape of the stored data or "
        "the code that deletes it, adds a service, or needs a manual step in the GCP project first."
    ) in check
    access = workflow.split("## GCP access of the sessions", 1)[1].split("\n## ", 1)[0]
    for required in (
        "| `./gcp-deploy.sh --env dev [--branch <name>]`, `./pipeline-deploy.sh --env dev [--branch <name>] [workflow] "
        "[entry] [ui-api] [ui] [step:<name>]`, with the checkout at `origin/main` or, with `--branch`, at the pushed "
        "commit of a reviewed PR (**Branch in `dev`** in [Paths](#paths)) | no stop, except the first deploy of a "
        "service that does not exist yet: it creates a resource, so the worker waits for the maintainer's go-ahead, "
        "and it is never made from a branch |",
        "only a clean checkout at `origin/main` or, with `--branch`, at the pushed commit of a branch that holds the "
        "latest `origin/main` (reviewed code is the only code that runs with the runtime accounts and their secrets)",
        "With `--branch` the script that runs is the branch's own copy: its checks catch mistakes, they are not a guard.",
        "and read all logs. Part of this is now normal work: code that an agent reviewed and the maintainer has not yet "
        "approved can run in `dev` with the runtime accounts (**Branch in `dev`** in [Paths](#paths)). It cannot change IAM",
    ):
        assert required in access, f"the GCP access section does not state {required!r}"
    claude = CLAUDE_MD.read_text(encoding="utf-8")
    real_runs = claude.split("- Real runs:", 1)[1].split("\n", 1)[0]
    assert real_runs.endswith(
        "Both can come before the merge, from the branch of a reviewed PR (\"Real run\" in the workflow document); "
        "`main` is then deployed again only if its git tree differs from the tested one, or if the PR is not merged."
    )
    assert (
        "runs only the functions that read the arguments and the files, the checks of the checkout, "
        "the confirmation and the exit"
    ) in claude
    security = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert (
        "read all logs. Code that an agent reviewed and the maintainer has not yet approved can run in `dev` (#327), "
        "with the runtime accounts: it reaches the paid APIs, the tokens in the requests and the data of the users of "
        "`dev`. The deploy scripts give `prod` only the code of `main`."
    ) in security

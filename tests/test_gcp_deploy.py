"""Checks on the deploy script ``gcp-deploy.sh``.

The script is run by the maintainer by hand, and by a worker session for ``dev``
in agents' mode (#233). These checks read its text, run ``bash -n`` on it (parse
without executing) and run only some of its functions: the confirmation and the exit,
with standard input in place of the terminal (#293), and the arguments and the checks
of the checkout, in temporary repositories with a local ``origin`` (#327). A session
never runs the whole script in a test, not even with stub commands. The checks of
#327 are also run on ``pipeline-deploy.sh``, by its own test file.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "gcp-deploy.sh"
READER = REPO_ROOT / "scripts" / "read-env.sh"
SETTINGS = REPO_ROOT / ".claude" / "settings.json"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_infra_runbook as runbook  # noqa: E402

GCLOUD_COMMAND = re.compile(
    r"\bgcloud (auth|services|builds|run|storage|secrets|artifacts)\b"
)
CHANGING_COMMAND = re.compile(r"\bgcloud (services enable|builds submit|run deploy)\b")


def script_text() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def code_lines() -> list[str]:
    """The lines of the script that are not comments."""
    return [
        line
        for line in script_text().splitlines()
        if not line.lstrip().startswith("#")
    ]


def code() -> str:
    return "\n".join(code_lines())


def first_line_matching(pattern: str) -> int:
    regex = re.compile(pattern)
    for number, line in enumerate(code_lines()):
        if regex.search(line):
            return number
    raise AssertionError(f"no line matches {pattern}")


def test_script_is_executable_and_parses():
    assert SCRIPT.stat().st_mode & 0o111
    assert script_text().startswith("#!/usr/bin/env bash\n")
    result = subprocess.run(
        ["bash", "-n", str(SCRIPT)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_terminal_check_comes_first():
    text = code()
    assert "/dev/tty" in text
    for name in ("CLAUDECODE", "AGENT_ROLE", "AGENT_GH_LOGIN"):
        assert name in text
    assert "-t 0" in text and "-t 1" in text
    assert re.search(r"read -r answer\s*</dev/tty", text)
    assert '"deploy"' in text
    terminal = first_line_matching(r"^step_terminal\(\)")
    assert terminal < first_line_matching(r"^step_checkout\(\)")
    # In main, the terminal step is the first step and the checkout the second.
    main = text[text.index("main() {") :]
    assert main.index("step_terminal") < main.index("step_checkout")
    assert main.index("step_checkout") < main.index("step_confirm")
    assert main.index("step_checkout") < main.index("read_config")
    assert main.index("read_config") < main.index("step_confirm")
    assert main.index("step_confirm") < main.index("read_setup")
    assert main.index("read_setup") < main.index("step_account")
    assert main.index("step_account") < main.index("step_build")
    assert main.index("step_build") < main.index("step_deploy")
    assert main.index("step_deploy") < main.index("step_checks")
    assert main.index("step_checks") < main.index("step_result")


def test_clean_tree_and_pull_come_before_any_gcloud_command():
    clean = first_line_matching(r"git status --porcelain")
    pull = first_line_matching(r"git pull --ff-only")
    # The first gcloud command of the run is in step_account, defined after
    # step_checkout; the functions run in the order of main (tested above).
    account = first_line_matching(r"^step_account\(\)")
    checkout = first_line_matching(r"^step_checkout\(\)")
    first_gcloud = next(
        number
        for number, line in enumerate(code_lines())
        if number > account and GCLOUD_COMMAND.search(line)
    )
    assert checkout < clean < pull < account < first_gcloud
    assert "git switch main" in code()
    assert "origin/main" in code()


def test_script_execs_the_pulled_copy():
    text = code()
    assert re.search(r"exec bash .*gcp-deploy\.sh", text)
    assert "GCP_DEPLOY_PULLED_AT" in text
    assert text.index("git pull --ff-only") < text.index("exec bash")


def test_gcp_env_is_read_as_data_and_never_sourced():
    text = code()
    assert "gcp.env" in text and "setup.sh" not in text
    assert not re.search(r"^\s*(source|\.)\s+\S*(gcp|config)", text, flags=re.MULTILINE)
    assert not re.search(r"\b(source|eval|bash|sh)\b[^\n]*(gcp\.env|\.env\b)", text.replace("gcp-deploy.sh", ""))
    for name in ("PROJECT_ID", "REGION", "BUCKET_NAME"):
        assert name in text
    assert "<<<" not in text.split("read_setup()")[1].split("step_account()")[0]
    reader = READER.read_text(encoding="utf-8")
    assert "<<<" not in reader and not re.search(r"\b(source|eval)\b[^\n]*\$(root|path|file)", reader)
    # It needs only these two names of config/<env>/app.env, besides the title.
    body = function_body("read_config")
    assert "FEED_SA" in body and "FEED_TOKEN_SECRET" in body
    assert "STEP_SA" not in text and "API_SECRET_NAME" not in text


def test_script_refuses_adc_only_in_the_default_configuration():
    code = "\n".join(code_lines())
    assert '"$HOME/.config/gcloud/application_default_credentials.json"' in code
    assert "CLOUDSDK_CONFIG" not in code
    setup = (REPO_ROOT / "infra" / "setup.md").read_text(encoding="utf-8")
    assert "no application default credentials in the default configuration" in setup


def test_script_never_logs_in_or_out():
    text = script_text()
    assert "gcloud auth login" not in text
    assert "application-default" not in text
    # The one gcloud config call reads the impersonation of agents' mode.
    assert "gcloud config set" not in text and "gcloud config unset" not in text
    assert re.findall(r"gcloud config \w+ \S+", text) == [
        "gcloud config get auth/impersonate_service_account"
    ]
    for line in code_lines():
        if "gcloud auth revoke" in line:
            assert re.match(r"\s*(echo|printf|say)\b", line), line


def test_active_account_is_checked_before_the_first_change():
    account = first_line_matching(r"status:ACTIVE")
    assert account < first_line_matching(CHANGING_COMMAND.pattern)
    assert "gcloud auth list" in code()


def test_trap_cleanup_deletes_the_cloud_build_buckets_and_keeps_the_api():
    text = code()
    assert re.search(r"trap on_exit EXIT", text)
    for signal in ("INT", "TERM", "HUP"):
        assert re.search(rf"trap '[^']*' {signal}\b", text)
    assert "gcloud storage rm --recursive" in text
    assert "_cloudbuild" in text
    assert "_${REGION}_cloudbuild" in text
    # The Cloud Build API stays enabled (#233): nothing disables or lists APIs.
    assert "gcloud services disable" not in text
    assert "gcloud services list" not in text
    assert "BUILD_ENABLED_BY_RUN" not in text and "APIS_BEFORE" not in text
    # The cleanup runs once the script has started changing the project.
    assert re.search(r"if \(\( CHANGING \)\); then\s+cleanup", text)
    assert text.index("CHANGING=1") < text.index("gcloud services enable")


def test_deploy_flags_and_live_maximum():
    text = code()
    assert "--max-instances=1" in text
    assert "--update-env-vars=" in text
    assert "--set-env-vars" not in script_text()
    # The service receives no token (#260): leaving out --set-secrets would keep the old one.
    assert "--clear-secrets" in text and "--set-secrets" not in text
    assert "--min-instances=0" in text
    assert "--memory=512Mi --cpu=1 --cpu-throttling" in text
    assert "autoscaling.knative.dev/maxScale" in text
    assert re.search(r'\[\[ \$max == "1" \]\]', text)


def test_service_level_maximum_is_set_and_checked():
    # #174: --max-instances sets the revision; --max sets the service, which
    # would otherwise stay at Cloud Run's default of 20.
    text = code()
    assert "--min-instances=0 --max-instances=1 --max=1" in text
    assert 'metadata.annotations."run.googleapis.com/maxScale"' in text
    assert re.search(r'\[\[ \$service_max == "1" \]\]', text)


def test_every_gcloud_command_names_the_project():
    text = code()
    assert text.count("--project") >= len(
        re.findall(r"\bgcloud (?:services|builds|run|storage|secrets)\b", text)
    )


def test_secrets_are_never_printed_or_written():
    text = code()
    joined = re.sub(r"\\\n\s*", " ", code()).splitlines()
    for line in joined:
        # FEED_TOKEN_SECRET is the name of the secret, not the token.
        if re.search(r"\b(FEED_TOKEN|SERVICE_URL)\b", line):
            if re.search(r"\b(echo|printf|say)\b", line):
                assert "| curl" in line, line
            if re.search(r"\$\{?(FEED_TOKEN|SERVICE_URL)\b", line):
                assert not re.search(r">>?\s*[\"$\w./]", line.replace(">/dev/null", "")), line
    assert not re.search(r"\bexport\s+(FEED_TOKEN|SERVICE_URL)\b", text)
    assert "tee" not in re.findall(r"\b\w+\b", text)
    # The address and the token reach curl on standard input only.
    assert "--config -" in text
    assert not re.search(r"curl [^\n]*\$(\{)?(FEED_TOKEN|SERVICE_URL)", text)


def test_every_curl_body_goes_nowhere_or_to_grep_q():
    curls = [line for line in code_lines() if re.search(r"\bcurl\b", line)]
    assert curls
    for line in curls:
        if "command -v" in line or "for tool" in line:
            continue
        assert "-o /dev/null" in line or "| grep -q" in line, line
    assert "<itunes:image" in code()


def test_log_folder_is_private_and_outside_the_repository():
    text = code()
    assert 'mktemp -d "${TMPDIR:-/tmp}/gcp-deploy.XXXXXX"' in text
    assert "build.log" in text and "deploy.log" in text


def test_script_has_no_real_identifier(monkeypatch):
    # The regional Cloud Build bucket is a derived name of the same kind.
    monkeypatch.setattr(
        runbook,
        "BUCKET_FORMS",
        runbook.BUCKET_FORMS | {"${PROJECT_ID}_${REGION}_cloudbuild"},
    )
    assert runbook.identifier_problems(script_text()) == []


def test_settings_have_the_deny_entries_and_no_allow():
    settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
    deny = settings["permissions"]["deny"]
    # Worker sessions run the script in agents' mode (#233): no entry names it.
    assert not [entry for entry in deny if "gcp-deploy.sh" in entry]
    # What a script runs is not matched; what a session types by hand is.
    for entry in ("Bash(gcloud * deploy*)", "Bash(gcloud * create*)", "Bash(gcloud * delete*)"):
        assert entry in deny
    assert "Read(~/.config/gcloud-agents/**)" in deny
    assert "Bash(*linkcast-ctl.sh reset*)" in settings["permissions"]["ask"]
    for name in ("setup.sh", "gcp.env"):
        assert f"Read(**/{name})" in deny
        assert f"Edit(**/{name})" in deny
    assert "Bash(*gcp-deploy.sh*)" not in deny
    assert "allow" not in settings["permissions"]


def function_body(name: str) -> str:
    text = code()
    start = text.index(f"{name}() {{")
    match = re.search(r"^}$", text[start:], flags=re.MULTILINE)
    assert match
    return text[start : start + match.end()]


def test_cleanup_deletes_both_buckets_on_every_owner_run_that_reached_the_build():
    body = function_body("cleanup")
    owner = body.index("if (( ! AGENTS )); then")
    assert owner < body.index("gcloud storage ls")
    rest = body[body.index("gcloud storage ls") :]
    assert 'gs://${PROJECT_ID}_cloudbuild"' in rest
    assert 'gs://${PROJECT_ID}_${REGION}_cloudbuild"' in rest
    assert rest.count("gcloud storage rm --recursive") == 2
    # Agents' mode uses no bucket of its own: only the local source goes.
    assert body.index("rm -rf") > body.index("progress_done")


def test_confirmation_is_asked_in_the_copy_that_runs_and_never_skipped():
    confirm = function_body("step_confirm")
    assert "GCP_DEPLOY_PULLED_AT" not in confirm
    assert "/dev/tty" in confirm and '"deploy"' in confirm
    # Only agents' mode returns before the question.
    assert confirm.index("return 0") < confirm.index("/dev/tty")
    assert confirm.index("if (( AGENTS )); then") < confirm.index("return 0")
    assert "GCP_DEPLOY_PULLED_AT" not in function_body("step_terminal")
    # Nothing that changes the project runs before the confirmation.
    text = code()
    main = text[text.index("main() {") :]
    assert main.index("step_confirm") < main.index("step_account")
    assert main.index("step_confirm") < main.index("step_build")
    # The marker skips only the pull.
    checkout = function_body("step_checkout")
    assert "GCP_DEPLOY_PULLED_AT" in checkout
    assert "read -r" not in checkout


def test_inherited_secret_variables_are_unset_before_their_assignments():
    text = code()
    unset = text.index("unset FEED_TOKEN SERVICE_URL")
    assert unset < text.index('SERVICE_URL=""')
    assert unset < text.index('FEED_TOKEN=""')
    assert unset < text.index("main() {")


def test_exit_trap_cannot_be_interrupted_during_the_cleanup():
    body = function_body("on_exit")
    assert "trap - EXIT\n" in body
    assert "trap '' INT TERM HUP" in body
    assert "trap - EXIT INT TERM HUP" not in body
    assert body.index("trap '' INT TERM HUP") < body.index("cleanup")


def test_clean_tree_check_fails_when_git_status_fails():
    body = function_body("step_checkout")
    assert re.search(r'dirty=\$\(git status --porcelain\) \|\| die', body)
    assert "[[ -z $dirty ]]" in body
    assert "$(git status --porcelain)" not in body.replace(
        "dirty=$(git status --porcelain)", ""
    )


def test_git_runs_without_hooks_and_fsmonitor():
    text = code()
    wrapper = re.search(r"^git\(\) \{(.*)\}$", text, flags=re.MULTILINE)
    assert wrapper
    assert "-c core.hooksPath=/dev/null" in wrapper.group(1)
    assert "-c core.fsmonitor=false" in wrapper.group(1)
    assert "command git" in wrapper.group(1)
    # The wrapper is defined before anything runs, and the only other
    # "command git" is none: every git call goes through it.
    assert text.count("command git") == 1
    assert text.index("git() {") < text.index("main() {")
    # The tool check must not be fooled by the wrapper.
    assert "type -P" in function_body("step_terminal")


def matches_deny_pattern(pattern: str, path: str) -> bool:
    """Match a ``Read(**/name)`` style pattern, where ``**/`` is any folders or none."""
    glob = pattern[pattern.index("(") + 1 : -1]
    regex = re.escape(glob).replace(r"\*\*/", "(?:.*/)?").replace(r"\*", "[^/]*")
    return re.fullmatch(regex, path) is not None


@pytest.mark.parametrize(
    "pattern", ["Read(**/setup.sh)", "Edit(**/setup.sh)", "Read(**/gcp.env)", "Edit(**/gcp.env)"]
)
def test_setup_deny_entries_match_the_local_files_and_not_the_runbook(pattern):
    # infra/setup.md, the templates and the app.env files stay readable and editable.
    assert not matches_deny_pattern(pattern, "infra/setup.md")
    assert not matches_deny_pattern(pattern, "config/dev/gcp.example.env")
    assert not matches_deny_pattern(pattern, "config/dev/app.env")
    name = "setup.sh" if "setup" in pattern else "gcp.env"
    assert matches_deny_pattern(pattern, name)
    assert matches_deny_pattern(pattern, f"infra/{name}")
    # The local file of prod (#276) has the same name, in its own folder.
    assert matches_deny_pattern(pattern, f"config/prod/{name}")


def test_script_takes_env_dev_or_prod_and_refuses_anything_else():
    args = function_body("parse_args")
    assert '[[ ( $# -eq 2 || ( $# -eq 4 && $3 == "--branch" ) ) && $1 == "--env" && ( $2 == "dev" || $2 == "prod" ) ]] || die "$USAGE"' in args
    assert 'USAGE="usage: ./gcp-deploy.sh --env dev|prod [--branch <name>]"' in code()
    assert 'parse_args "$@"' in function_body("step_terminal")
    main = code()[code().index("main() {") :]
    assert 'step_terminal "$@"' in main
    # The arguments survive the pull: the copy that runs gets them all.
    assert 'exec bash "$root/gcp-deploy.sh" "$@"' in function_body("step_checkout")
    assert "set --" not in code() and "shift" not in function_body("step_terminal")


def test_deploy_names_the_service_account_secret_and_folder_of_the_environment():
    text = code()
    assert 'SERVICE="linkcast-feed-${ENVIRONMENT}"' in text
    assert 'gcloud run deploy "$SERVICE"' in text
    # The account and the secret are the variables of config/<env>/app.env, which
    # hold the names in use today, for both environments.
    assert '--service-account="${FEED_SA}@${PROJECT_ID}.iam.gserviceaccount.com"' in text
    assert "AUDIO_PREFIX=${ENVIRONMENT}/,FEED_TITLE=${FEED_TITLE}" in text
    assert '--secret="$FEED_TOKEN_SECRET"' in text
    for env in ("dev", "prod"):
        config = (REPO_ROOT / "config" / env / "app.env").read_text(encoding="utf-8")
        assert f"\nFEED_SA=linkcast-feed-{env}\n" in config
        assert f"\nFEED_TOKEN_SECRET=feed-token-{env}\n" in config
    assert not re.search(r"gcloud run (deploy|services \w+) linkcast\b", text)
    for old in ("test/", "linkcast-run", "--secret=feed-token "):
        assert old not in script_text()


# ------------------------------------------------ agents' mode (#233)


def test_agents_mode_is_chosen_by_the_role_and_asks_nothing_on_a_terminal():
    terminal = function_body("step_terminal")
    assert re.search(r"if \[\[ -n \$\{AGENT_ROLE:-\} \]\]; then\s+AGENTS=1", terminal)
    # Without a role, a Claude Code shell or a preset login is still refused.
    assert "CLAUDECODE" in terminal and "AGENT_GH_LOGIN" in terminal
    assert terminal.index("AGENTS=1") < terminal.index("/dev/tty")
    assert "if (( ! AGENTS )); then" in terminal
    assert '[[ $ENVIRONMENT == "dev" ]] || die "agents\' mode deploys dev only"' in function_body("parse_args")


def test_agents_mode_needs_the_impersonation_before_anything_changes():
    account = function_body("step_account")
    assert "gcloud config get auth/impersonate_service_account" in account
    assert '"${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com"' in account
    assert "gcloud does not impersonate the agents' account" in account
    # The owner's checks stay in the other branch.
    assert account.index("if (( AGENTS )); then") < account.index("status:ACTIVE")
    assert "application_default_credentials.json" in account
    main = code()[code().index("main() {") :]
    assert main.index("read_config") < main.index("step_account") < main.index("step_build")
    assert "AGENT_SA" in function_body("read_config")
    assert "AGENT_SA" not in (REPO_ROOT / "config" / "prod" / "app.env").read_text(encoding="utf-8")


def test_agents_mode_runs_only_reviewed_code_without_switching_or_pulling():
    checkout = function_body("step_checkout")
    agents = checkout[checkout.index("if (( AGENTS )); then") :].split("\n  fi\n", 1)[0]
    assert "git fetch origin" in agents
    # Without --branch only origin/main passes; with it, the checks of check_branch (#327).
    without = 'else\n      [[ $(git rev-parse HEAD) == "$(git rev-parse origin/main)" ]] || die "HEAD is not origin/main"'
    assert without in agents
    assert agents.index("git fetch origin") < agents.index("if [[ -n $BRANCH ]]; then") < agents.index("check_branch")
    assert "return 0" in agents
    for body in (agents, function_body("check_branch")):
        assert "git switch" not in body and "git pull" not in body and "exec bash" not in body
    # The clean tree is checked before the branch of agents' mode.
    assert checkout.index("git status --porcelain") < checkout.index("if (( AGENTS )); then")


def test_agents_mode_builds_as_the_agents_account_with_no_api_call():
    build = function_body("step_build")
    assert build.count("gcloud services enable") == 1
    assert build.index("else") < build.index("gcloud services enable")
    assert '--service-account "projects/${PROJECT_ID}/serviceAccounts/${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com"' in build
    assert '--gcs-source-staging-dir "gs://${PIPELINE_BUCKET}/dev/build/source"' in build
    assert '--gcs-log-dir "gs://${PIPELINE_BUCKET}/dev/build/logs"' in build
    assert '${build_args[@]+"${build_args[@]}"}' in build


def test_agents_mode_never_reads_the_feed_token_and_says_so():
    checks = function_body("step_checks")
    # The token is read in one function, called in the maintainer's mode only.
    assert "gcloud secrets" not in checks
    assert "  if (( ! AGENTS )); then\n    read_feed_token\n  fi" in checks
    assert "WITH_TOKEN=1" in function_body("read_feed_token")
    assert "checks with the feed token skipped" in checks
    # Every line that uses the token sits inside a guard (four spaces or more).
    for line in checks.splitlines():
        if "$FEED_TOKEN" in line and "gcloud secrets" not in line:
            assert line.startswith("    "), line
    # The checks with a wrong or missing token run in both modes.
    for name in ("wrong token, feed", "wrong token, mp3", "no token, feed", "empty token, feed", "no token, mp3", "cover with a wrong token"):
        line = next(line for line in checks.splitlines() if f'"{name}"' in line)
        assert line.startswith("  check_status"), line


def test_agents_mode_deploys_the_feed_service_with_no_invoker_flag():
    deploy = function_body("step_deploy")
    # The flag is set in one place, inside the guard of the maintainer's mode.
    assert deploy.count("allow-unauthenticated") == 1
    assert "local invoker_args=()\n  if (( ! AGENTS )); then\n    invoker_args=(--allow-unauthenticated)\n  fi" in deploy


def test_main_uploads_the_files_after_the_deploy_and_before_the_checks():
    """#288: without step_files the first deploy of an environment has no cover and no test episode."""
    assert "  step_deploy\n  step_files\n  step_checks\n" in function_body("main")


def test_gcp_env_falls_back_to_the_main_checkout_in_a_worktree():
    assert 'read_gcp_env "$PWD" "$ENVIRONMENT"' in function_body("read_setup")
    body = READER.read_text(encoding="utf-8")
    body = body[body.index("read_gcp_env() {") :]
    assert "rev-parse --path-format=absolute --git-common-dir" in body
    # The fallback is tried only when the checkout has no file.
    assert body.index("if [[ ! -f $path ]]; then") < body.index("git -C")
    assert "copy config/$env/gcp.example.env to it" in body


def test_agents_mode_refuses_when_the_active_account_is_not_the_agents_google_account():
    account = function_body("step_account")
    agents = account[account.index("if (( AGENTS )); then") : account.index("else")]
    assert '[[ -n $AGENT_GOOGLE_ACCOUNT ]] || die "AGENT_GOOGLE_ACCOUNT is empty in config/${ENVIRONMENT}/gcp.env"' in agents
    assert "gcloud auth list --format='value(account)'" in agents and "status:ACTIVE" not in agents
    assert '[[ $active == "$AGENT_GOOGLE_ACCOUNT" ]]' in agents
    # The messages never print an address.
    for line in agents.splitlines():
        if "die " in line:
            message = line.split("die ", 1)[1]
            assert "$" not in message.replace("${ENVIRONMENT}", ""), line
    # gcp.env is read as data into that variable.
    assert re.search(r'^GCP_ENV_NAMES=".*\bAGENT_GOOGLE_ACCOUNT\b.*"$', READER.read_text(encoding="utf-8"), flags=re.MULTILINE)


# ------------------------------------------------ the deploy prompt (#293)


ASK = "Type deploy to continue, or press Enter to cancel: "
WRONG = "That is not deploy: nothing has changed."
CANCELLED = "Cancelled: nothing has changed."


def run_confirmation(script: Path, answers: str, agents: int = 0, after: str = "echo continued"):
    """Run step_confirm and on_exit of a script, with standard input for /dev/tty."""
    text = script.read_text(encoding="utf-8")
    parts = [re.search(rf"^{name}\(\) \{{.*?^\}}$", text, flags=re.MULTILINE | re.DOTALL).group() for name in ("on_exit", "step_confirm")]
    program = "\n".join([
        "set -euo pipefail",
        'say() { printf "%s\\n" "$*"; }',
        'die() { printf "deploy: %s\\n" "$*" >&2; exit 1; }',
        "cleanup() { :; }",
        f"AGENTS={agents}",
        'STEP=start WORK="" CHANGING=0 CLEANUP_FAILED=0 CANCELLED=0',
        'ENVIRONMENT=dev SERVICE=service SEL_STEPS="" MOCK_STEPS=""',
        "DEPLOY_WORKFLOW=0 DEPLOY_ENTRY=0 DEPLOY_UI_API=0 DEPLOY_UI=0 NEED_BUILD_API=0",
        *[part.replace("/dev/tty", "/dev/stdin") for part in parts],
        "trap on_exit EXIT",
        "step_confirm",
        after,
    ])
    return subprocess.run(["bash", "-c", program], input=answers, capture_output=True, text=True, check=False, timeout=30)


def check_the_prompt(script: Path):
    asked = run_confirmation(script, "deploy\n")
    assert asked.returncode == 0, asked.stderr
    assert ASK in asked.stdout and "continued" in asked.stdout and WRONG not in asked.stdout

    again = run_confirmation(script, "yes\ndeploy\n")
    assert again.returncode == 0, again.stderr
    assert again.stdout.count(ASK) == 2 and again.stdout.count(WRONG) == 1 and "continued" in again.stdout

    # Enter, and end of input (Ctrl+D), with and without a word before it.
    for answers in ("\n", "", "yes\n", "dep"):
        cancelled = run_confirmation(script, answers)
        assert cancelled.returncode == 1, answers
        assert CANCELLED in cancelled.stdout + cancelled.stderr
        assert "continued" not in cancelled.stdout and "FAILED" not in cancelled.stderr

    agents = run_confirmation(script, "", agents=1)
    assert agents.returncode == 0, agents.stderr
    assert "Type deploy" not in agents.stdout and "continued" in agents.stdout

    failed = run_confirmation(script, "deploy\n", after="STEP=build; exit 3")
    assert failed.returncode == 3
    assert "FAILED at step: build (exit code 3)" in failed.stderr


def test_a_wrong_word_asks_again_and_enter_cancels_without_failed():
    check_the_prompt(SCRIPT)


# ------------------------------------------------ a branch in dev (#327)


BRANCH = "issue/1/impl-1"
NEVER_FROM_A_BRANCH = (
    "gcp-deploy.sh",
    "pipeline-deploy.sh",
    "scripts/read-env.sh",
    "src/linkcast/pipeline/step_runs.schema.json",
)
NOT_FOR_THE_MAINTAINER = "--branch is for a worker session, for dev only"


def git_env() -> dict[str, str]:
    """No configuration of the machine (signing, hooks) and no repository of the caller."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    for role in ("AUTHOR", "COMMITTER"):
        env |= {f"GIT_{role}_NAME": "test", f"GIT_{role}_EMAIL": "test@example.com"}
    return env


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, env=git_env(), capture_output=True, text=True, check=False)
    assert result.returncode == 0, (args, result.stderr)
    return result.stdout.strip()


def commit_file(repo: Path, name: str, content: str) -> None:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(content, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-qm", f"change {name}")


def usage_line(script: Path) -> str:
    return re.search(r'^USAGE="(.*)"$', script.read_text(encoding="utf-8"), flags=re.MULTILINE).group(1)


def harness(script: Path, last: str) -> str:
    """The variables and the functions that read the arguments and check the checkout, then ``last``."""
    text = script.read_text(encoding="utf-8")
    names = ["parse_args", "parse_parts", "step_checkout", "check_branch"]
    functions = [
        match.group()
        for name in names
        if (match := re.search(rf"^{name}\(\) \{{.*?^\}}$", text, flags=re.MULTILINE | re.DOTALL))
    ]
    start = text.index('\nSTEP="start"\n')
    return "\n".join([
        "set -euo pipefail",
        'say() { printf "%s\\n" "$*"; }',
        'die() { printf "deploy: %s\\n" "$*" >&2; exit 1; }',
        re.search(r"^git\(\) \{.*\}$", text, flags=re.MULTILINE).group(),
        text[start : text.index("\nsay() {", start)],
        *functions,
        last,
    ])


def branch_repo(folder: Path) -> Path:
    """A clone with ``main`` and ``BRANCH``, both pushed, checked out on ``BRANCH``."""
    folder.mkdir(exist_ok=True)
    origin, repo = folder / "origin.git", folder / "work"
    git(folder, "init", "-q", "--bare", "-b", "main", str(origin))
    git(folder, "init", "-q", "-b", "main", str(repo))
    # The harness sits in the checkout, as the script does, and does not dirty it.
    (repo / ".git" / "info" / "exclude").write_text("harness.sh\n", encoding="utf-8")
    for name in (*NEVER_FROM_A_BRANCH, "notes.txt"):
        commit_file(repo, name, f"{name} of main\n")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "switch", "-q", "-c", BRANCH)
    commit_file(repo, "notes.txt", "a harmless change\n")
    git(repo, "push", "-q", "-u", "origin", BRANCH)
    return repo


def checkout_of(script: Path, repo: Path, *args: str) -> subprocess.CompletedProcess:
    """parse_args and step_checkout of the script in agents' mode, started outside ``repo``."""
    program = repo / "harness.sh"
    program.write_text(harness(script, 'AGENTS=1\nparse_args "$@"\nstep_checkout "$@"\necho passed\n'), encoding="utf-8")
    return subprocess.run(
        ["bash", str(program), *args], cwd=repo.parent, env=git_env(), capture_output=True, text=True, check=False, timeout=60
    )


def assert_passed(result: subprocess.CompletedProcess, repo: Path, branch: str = BRANCH) -> None:
    commit = git(repo, "rev-parse", "--short=12", "HEAD")
    assert result.returncode == 0, result.stderr
    assert len(commit) == 12
    assert f"Deploying the branch {branch} at commit {commit}, not origin/main" in result.stdout.splitlines()
    assert "passed" in result.stdout


def assert_refused(result: subprocess.CompletedProcess, message: str) -> None:
    assert result.returncode == 1, result.stdout
    assert result.stderr.splitlines()[-1] == f"deploy: {message}"
    assert "passed" not in result.stdout and "Deploying the branch" not in result.stdout


def a_pushed_branch_passes_and_its_commit_is_printed(script: Path, tmp_path: Path):
    repo = branch_repo(tmp_path)
    assert_passed(checkout_of(script, repo, "--env", "dev", "--branch", BRANCH), repo)


def a_detached_head_passes(script: Path, tmp_path: Path):
    repo = branch_repo(tmp_path)
    git(repo, "switch", "-q", "--detach", f"origin/{BRANCH}")
    assert_passed(checkout_of(script, repo, "--env", "dev", "--branch", BRANCH), repo)


def a_worktree_passes(script: Path, tmp_path: Path):
    repo = branch_repo(tmp_path)
    git(repo, "switch", "-q", "main")
    worktree = tmp_path / "worktree"
    git(repo, "worktree", "add", "-q", str(worktree), BRANCH)
    assert_passed(checkout_of(script, worktree, "--env", "dev", "--branch", BRANCH), worktree)


def a_tree_that_is_not_clean_is_refused(script: Path, tmp_path: Path):
    repo = branch_repo(tmp_path)
    message = "the working tree is not clean (untracked files included)"
    (repo / "new.txt").write_text("untracked\n", encoding="utf-8")
    assert_refused(checkout_of(script, repo, "--env", "dev", "--branch", BRANCH), message)
    (repo / "new.txt").unlink()
    (repo / "notes.txt").write_text("not committed\n", encoding="utf-8")
    assert_refused(checkout_of(script, repo, "--env", "dev", "--branch", BRANCH), message)


def a_failed_fetch_is_refused(script: Path, tmp_path: Path):
    repo = branch_repo(tmp_path)
    git(repo, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    assert_refused(checkout_of(script, repo, "--env", "dev", "--branch", BRANCH), "could not fetch origin")


def a_branch_that_is_not_on_origin_is_refused(script: Path, tmp_path: Path):
    repo = branch_repo(tmp_path)
    git(repo, "switch", "-q", "-c", "issue/2/impl-1")
    result = checkout_of(script, repo, "--env", "dev", "--branch", "issue/2/impl-1")
    assert_refused(result, "branch issue/2/impl-1 is not on origin")
    # Deleted on origin after the last fetch: it is read at that moment.
    git(repo, "switch", "-q", BRANCH)
    git(tmp_path / "origin.git", "branch", "-q", "-D", BRANCH)
    result = checkout_of(script, repo, "--env", "dev", "--branch", BRANCH)
    assert_refused(result, f"branch {BRANCH} is not on origin")


def a_head_that_is_not_the_pushed_commit_is_refused(script: Path, tmp_path: Path):
    repo = branch_repo(tmp_path)
    message = f"HEAD is not the pushed commit of {BRANCH}"
    git(repo, "switch", "-q", "main")
    assert_refused(checkout_of(script, repo, "--env", "dev", "--branch", BRANCH), message)
    git(repo, "switch", "-q", BRANCH)
    commit_file(repo, "notes.txt", "not pushed\n")
    assert_refused(checkout_of(script, repo, "--env", "dev", "--branch", BRANCH), message)


def a_branch_without_the_latest_main_is_refused(script: Path, tmp_path: Path):
    repo = branch_repo(tmp_path)
    # Another clone moves main: only the fetch of the script can see it.
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(tmp_path / "origin.git"), str(other))
    commit_file(other, "newer.txt", "newer\n")
    git(other, "push", "-q", "origin", "main")
    result = checkout_of(script, repo, "--env", "dev", "--branch", BRANCH)
    assert_refused(result, f"{BRANCH} does not hold the latest origin/main")


def each_file_never_deployed_from_a_branch_is_refused(script: Path, tmp_path: Path):
    for number, name in enumerate(NEVER_FROM_A_BRANCH):
        repo = branch_repo(tmp_path / str(number))
        commit_file(repo, name, "changed on the branch\n")
        git(repo, "push", "-q")
        result = checkout_of(script, repo, "--env", "dev", "--branch", BRANCH)
        assert_refused(result, f"never deployed from a branch: {name}")


def a_renamed_file_is_refused_and_every_file_is_named(script: Path, tmp_path: Path):
    repo = branch_repo(tmp_path)
    git(repo, "mv", "gcp-deploy.sh", "renamed.sh")
    git(repo, "commit", "-qm", "rename")
    commit_file(repo, "scripts/read-env.sh", "changed on the branch\n")
    git(repo, "push", "-q")
    result = checkout_of(script, repo, "--env", "dev", "--branch", BRANCH)
    assert_refused(result, "never deployed from a branch: gcp-deploy.sh scripts/read-env.sh")


def without_a_branch_only_origin_main_passes(script: Path, tmp_path: Path):
    repo = branch_repo(tmp_path)
    assert_refused(checkout_of(script, repo, "--env", "dev"), "HEAD is not origin/main")
    git(repo, "switch", "-q", "main")
    result = checkout_of(script, repo, "--env", "dev")
    assert result.returncode == 0, result.stderr
    assert "passed" in result.stdout and "Deploying the branch" not in result.stdout


def the_checks_come_in_their_order(script: Path, tmp_path: Path):
    repo = branch_repo(tmp_path)
    commit_file(repo, "gcp-deploy.sh", "changed on the branch\n")
    git(repo, "push", "-q")
    git(repo, "switch", "-q", "main")
    commit_file(repo, "newer.txt", "newer\n")
    git(repo, "push", "-q")
    git(repo, "switch", "-q", BRANCH)
    arguments = ("--env", "dev", "--branch", BRANCH)
    assert_refused(checkout_of(script, repo, *arguments), f"{BRANCH} does not hold the latest origin/main")
    commit_file(repo, "notes.txt", "not pushed\n")
    assert_refused(checkout_of(script, repo, *arguments), f"HEAD is not the pushed commit of {BRANCH}")
    (repo / "new.txt").write_text("untracked\n", encoding="utf-8")
    result = checkout_of(script, repo, "--env", "dev", "--branch", "issue/2/impl-1")
    assert_refused(result, "the working tree is not clean (untracked files included)")


def arguments_of(script: Path, agents: int, *args: str, env: dict[str, str] | None = None):
    """parse_args of the script, with git and gcloud that only say they were called."""
    program = harness(script, "\n".join([
        "git() { echo called-git; }",
        "gcloud() { echo called-gcloud; }",
        f"AGENTS={agents}",
        'parse_args "$@"',
        'printf "env=%s branch=%s\\n" "$ENVIRONMENT" "$BRANCH"',
        'printf "workflow=%s entry=%s steps=%s\\n" "${DEPLOY_WORKFLOW:-}" "${DEPLOY_ENTRY:-}" "${SEL_STEPS:-}"',
    ]))
    return subprocess.run(
        ["bash", "-c", program, "bash", *args], env={**git_env(), **(env or {})}, capture_output=True, text=True, check=False
    )


def assert_stopped(result: subprocess.CompletedProcess, message: str) -> None:
    assert result.returncode == 1, result.stdout
    assert result.stderr == f"deploy: {message}\n"
    assert result.stdout == ""


def a_worker_session_names_a_branch(script: Path, tmp_path: Path):
    for name in (BRANCH, "direct/topic_2.x", "1"):
        result = arguments_of(script, 1, "--env", "dev", "--branch", name)
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[0] == f"env=dev branch={name}"


def wrong_and_missing_names_get_the_usage(script: Path, tmp_path: Path):
    names = ["", "-x", "--upload-pack=x", ".x", "/x", "_x", "a b", "a;b", "a*", "a:b", "a~1", "a^", "+a", "a$b"]
    for name in names:
        assert_stopped(arguments_of(script, 1, "--env", "dev", "--branch", name), usage_line(script))
    assert_stopped(arguments_of(script, 1, "--env", "dev", "--branch"), usage_line(script))
    # The one place is right after the environment.
    assert_stopped(arguments_of(script, 1, "--env", "dev", "workflow", "--branch", BRANCH), usage_line(script))
    assert_stopped(arguments_of(script, 1, "--branch", BRANCH, "--env", "dev"), usage_line(script))


def the_maintainers_mode_and_prod_refuse_a_branch(script: Path, tmp_path: Path):
    for env in ("dev", "prod"):
        assert_stopped(arguments_of(script, 0, "--env", env, "--branch", BRANCH), NOT_FOR_THE_MAINTAINER)
    assert_stopped(arguments_of(script, 1, "--env", "prod", "--branch", BRANCH), "agents' mode deploys dev only")


def without_a_branch_the_arguments_are_read_as_before(script: Path, tmp_path: Path):
    for agents, env in ((0, "dev"), (0, "prod"), (1, "dev")):
        # A BRANCH of the shell is never used.
        result = arguments_of(script, agents, "--env", env, env={"BRANCH": BRANCH})
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[0] == f"env={env} branch="
    assert_stopped(arguments_of(script, 1, "--env", "prod"), "agents' mode deploys dev only")
    for args in ([], ["--env"], ["dev"], ["--env", "test"], ["--env=dev"], ["--env", "dev", "extra"]):
        assert_stopped(arguments_of(script, 0, *args), usage_line(script))


BRANCH_CHECKS = [
    a_pushed_branch_passes_and_its_commit_is_printed,
    a_detached_head_passes,
    a_worktree_passes,
    a_tree_that_is_not_clean_is_refused,
    a_failed_fetch_is_refused,
    a_branch_that_is_not_on_origin_is_refused,
    a_head_that_is_not_the_pushed_commit_is_refused,
    a_branch_without_the_latest_main_is_refused,
    each_file_never_deployed_from_a_branch_is_refused,
    a_renamed_file_is_refused_and_every_file_is_named,
    without_a_branch_only_origin_main_passes,
    the_checks_come_in_their_order,
    a_worker_session_names_a_branch,
    wrong_and_missing_names_get_the_usage,
    the_maintainers_mode_and_prod_refuse_a_branch,
    without_a_branch_the_arguments_are_read_as_before,
]


@pytest.mark.parametrize("check", BRANCH_CHECKS, ids=lambda check: check.__name__)
def test_branch_deploy(check, tmp_path):
    check(SCRIPT, tmp_path)

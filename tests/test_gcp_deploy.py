"""Checks on the deploy script ``gcp-deploy.sh``.

The script is run by the maintainer by hand, between a login and a revocation
typed by hand. These checks read its text and run only ``bash -n`` on it
(parse without executing): a session never runs the script, not even with stub
commands.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "gcp-deploy.sh"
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


def test_strict_mode_and_main_called_last():
    body = code_lines()
    assert "set -euo pipefail" in body
    assert "umask 077" in body
    assert body[-1] == 'main "$@"'
    assert not re.search(r"^\s*set -\w*x", code(), flags=re.MULTILINE)
    assert "set -x" not in script_text()
    assert "xtrace" not in script_text()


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
    # It needs only these two names of config/<env>.env, besides the title.
    body = function_body("read_config")
    assert "FEED_SA" in body and "FEED_TOKEN_SECRET" in body
    assert "STEP_SA" not in text and "API_SECRET_NAME" not in text


def test_script_never_logs_in_or_out():
    text = script_text()
    assert "gcloud auth login" not in text
    assert "application-default" not in text
    assert "gcloud config set" not in text
    assert "gcloud config" not in text
    for line in code_lines():
        if "gcloud auth revoke" in line:
            assert re.match(r"\s*(echo|printf|say)\b", line), line


def test_active_account_is_checked_before_the_first_change():
    account = first_line_matching(r"status:ACTIVE")
    assert account < first_line_matching(CHANGING_COMMAND.pattern)
    assert "gcloud auth list" in code()


def test_there_is_no_revoke_reminder():
    assert "revoke" not in script_text()
    assert "REMIND" not in script_text()
    assert "Logs kept in" in code()


def test_trap_cleanup_disables_cloud_build_and_deletes_its_bucket():
    text = code()
    assert re.search(r"trap on_exit EXIT", text)
    for signal in ("INT", "TERM", "HUP"):
        assert re.search(rf"trap '[^']*' {signal}\b", text)
    assert "gcloud services disable cloudbuild.googleapis.com" in text
    assert "gcloud storage rm --recursive" in text
    assert "_cloudbuild" in text
    assert "_${REGION}_cloudbuild" in text
    assert "gcloud services list --enabled" in text
    assert "comm " in text
    # The cleanup runs once the script has started changing the project.
    assert re.search(r"if \(\( CHANGING \)\); then\s+cleanup", text)
    assert text.index("CHANGING=1") < text.index("gcloud services enable")


def test_build_uses_git_archive_and_the_commit_as_tag():
    text = code()
    assert "git archive HEAD" in text
    assert "gcloud builds submit" in text
    assert "git rev-parse --short=12 HEAD" in text
    assert '--tag "${IMAGE_REPO}:${COMMIT}"' in text
    assert '--image="${IMAGE_REPO}:${COMMIT}"' in text
    assert "PERMISSION_DENIED" in text
    assert "sleep 60" in text
    assert "add-iam-policy-binding" not in text
    assert "--allow-unauthenticated" not in script_text()


def test_build_source_is_extracted_under_a_readable_umask():
    # The container runs as a non-root user: files extracted under umask 077
    # (set at the top of the script) would be unreadable inside the image.
    assert '( umask 022; git archive HEAD | tar -x -C "$SRC" )' in code()
    assert code().count("tar -x") == 1


def test_deploy_flags_and_live_maximum():
    text = code()
    assert "--max-instances=1" in text
    assert "--update-env-vars=" in text
    assert "--set-env-vars" not in script_text()
    assert '--set-secrets="FEED_TOKEN=${FEED_TOKEN_SECRET}:latest"' in text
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


def test_script_never_touches_cloud_trace():
    assert "cloudtrace" not in code().lower()


def test_checks_expect_the_statuses_of_the_runbook():
    text = code()
    wanted = re.findall(r"check_status \"[^\"]+\" (\"[^\"]+\"|\w+)", text)
    assert [w.strip('"') for w in wanted] == [
        "200", "206", "404", "404", "404", "404", "404", "200 image/png", "404", "404",
    ]
    assert "linkcast-cover-v1.png" in text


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
    for shell in ("", "bash ", "sh ", "zsh "):
        assert f"Bash({shell}./gcp-deploy.sh*)" in deny
    for shell in ("bash ", "sh ", "zsh "):
        assert f"Bash({shell}gcp-deploy.sh*)" in deny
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


def test_cleanup_deletes_both_buckets_on_every_run_that_reached_the_build():
    body = function_body("cleanup")
    disable = body.index("gcloud services disable cloudbuild.googleapis.com")
    first_if = body.index("if (( BUILD_ENABLED_BY_RUN ))")
    after_disable = body.index("gcloud storage ls")
    # Only the disable depends on this run having enabled the API.
    assert first_if < disable < after_disable
    rest = body[after_disable:]
    assert "BUILD_ENABLED_BY_RUN" not in rest
    assert 'gs://${PROJECT_ID}_cloudbuild"' in rest
    assert 'gs://${PROJECT_ID}_${REGION}_cloudbuild"' in rest
    assert rest.count("gcloud storage rm --recursive") == 2


def test_confirmation_is_asked_in_the_copy_that_runs_and_never_skipped():
    confirm = function_body("step_confirm")
    assert "GCP_DEPLOY_PULLED_AT" not in confirm
    assert "/dev/tty" in confirm and '"deploy"' in confirm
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
    # infra/setup.md, gcp.example.env and config/*.env stay readable and editable.
    assert not matches_deny_pattern(pattern, "infra/setup.md")
    assert not matches_deny_pattern(pattern, "gcp.example.env")
    assert not matches_deny_pattern(pattern, "config/dev.env")
    name = "setup.sh" if "setup" in pattern else "gcp.env"
    assert matches_deny_pattern(pattern, name)
    assert matches_deny_pattern(pattern, f"infra/{name}")


LONG_COMMAND = re.compile(
    r"\bgcloud (builds submit|run deploy|workflows deploy|services (enable|disable))\b"
)


def test_every_long_gcloud_call_is_preceded_by_a_progress_line():
    lines = code_lines()
    found = 0
    for number, line in enumerate(lines):
        if LONG_COMMAND.search(line):
            found += 1
            assert any(
                previous.lstrip().startswith("progress ")
                for previous in lines[max(0, number - 6) : number]
            ), line
    assert found >= 4
    assert "Total time:" in code()


def test_script_takes_dev_or_prod_and_refuses_anything_else():
    terminal = function_body("step_terminal")
    assert '[[ ${1:-} == "dev" || ${1:-} == "prod" ]] || die "$USAGE"' in terminal
    assert 'USAGE="usage: ./gcp-deploy.sh dev|prod"' in code()
    main = code()[code().index("main() {") :]
    assert 'step_terminal "$@"' in main
    assert 'read_config "$1"' in main
    assert 'exec bash "$root/gcp-deploy.sh" "$@"' in function_body("step_checkout")


def test_deploy_names_the_service_account_secret_and_folder_of_the_environment():
    text = code()
    assert 'SERVICE="linkcast-feed-${ENVIRONMENT}"' in text
    assert 'gcloud run deploy "$SERVICE"' in text
    # The account and the secret are the variables of config/<env>.env, which
    # hold the names in use today, for both environments.
    assert '--service-account="${FEED_SA}@${PROJECT_ID}.iam.gserviceaccount.com"' in text
    assert "AUDIO_PREFIX=${ENVIRONMENT}/,FEED_TITLE=${FEED_TITLE}" in text
    assert '--secret="$FEED_TOKEN_SECRET"' in text
    for env in ("dev", "prod"):
        config = (REPO_ROOT / "config" / f"{env}.env").read_text(encoding="utf-8")
        assert f"\nFEED_SA=linkcast-feed-{env}\n" in config
        assert f"\nFEED_TOKEN_SECRET=feed-token-{env}\n" in config
    assert not re.search(r"gcloud run (deploy|services \w+) linkcast\b", text)
    for old in ("test/", "linkcast-run", "--secret=feed-token "):
        assert old not in script_text()


def test_title_is_read_from_the_config_of_the_environment_as_data():
    body = function_body("read_config")
    assert 'config/$1.env' in body
    assert "FEED_TITLE" in body and "parse_assignment" in body
    assert not re.search(r"\b(source|eval)\b", body)
    pattern = re.search(r"FEED_TITLE\) \[\[ \$P_VALUE =~ \^(\[.*?\]\+)\$ \]\]", body)
    assert pattern, "FEED_TITLE is matched by a closed set of characters"
    # The quotes around a value with spaces are not part of the title.
    for env, line in (("dev", 'FEED_TITLE="LinkCast (dev)"'), ("prod", "FEED_TITLE=LinkCast")):
        config = (REPO_ROOT / "config" / f"{env}.env").read_text(encoding="utf-8")
        assert f"\n{line}\n" in config
    # The title is inside a comma-separated list of variables: no comma allowed.
    assert "," not in pattern.group(1)

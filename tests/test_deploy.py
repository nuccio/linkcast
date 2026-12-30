"""Checks on the deploy script ``deploy.sh``.

The script is run by the maintainer by hand, and by a worker session for ``dev``
in agents' mode (#233), and by the release trigger in unattended mode (#356). A test never runs the whole script: the harness reads it
without its last line, which calls ``main``, and runs only some functions, with a
fake ``gcloud`` and ``curl`` and in temporary repositories with a local ``origin``.
"""

import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "deploy.sh"
READER = REPO_ROOT / "scripts" / "read-env.sh"
SETTINGS = REPO_ROOT / ".claude" / "settings.json"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_infra_runbook as runbook  # noqa: E402

STEPS = ["extraction", "rewrite", "audio", "mp3", "feed"]
BRANCH = "issue/1/impl-1"
NEVER_FROM_A_BRANCH = (
    "deploy.sh",
    "scripts/read-env.sh",
    "src/linkcast/pipeline/step_runs.schema.json",
    "config/dev/app.env",
    "infra/terraform/services/main.tf",
    "infra/terraform/services-dev/main.tf",
)


def script_text() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def code() -> str:
    """The lines of the script that are not comments."""
    return "\n".join(line for line in script_text().splitlines() if not line.lstrip().startswith("#"))


def function_body(name: str) -> str:
    text = code()
    start = text.index(f"\n{name}() {{")
    return text[start : text.index("\n}\n", start)]


def command(start: str) -> str:
    """The shell command that begins with ``start``, with its continuation lines joined."""
    match = re.search(rf"^\s*{re.escape(start)}.*?(?<!\\)$", code(), flags=re.MULTILINE | re.DOTALL)
    assert match, start
    return re.sub(r"\\\n\s*", " ", match.group(0))


def library() -> str:
    """The script without the call of ``main``, with standard input for /dev/tty."""
    text = script_text()
    assert text.endswith('\nmain "$@"\n')
    return text.removesuffix('main "$@"\n').replace("/dev/tty", "/dev/stdin")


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


def make_repo(folder: Path) -> Path:
    """A clone of a bare ``origin`` with ``main`` pushed."""
    folder.mkdir(exist_ok=True)
    origin, repo = folder / "origin.git", folder / "work"
    git(folder, "init", "-q", "--bare", "-b", "main", str(origin))
    git(folder, "init", "-q", "-b", "main", str(repo))
    # The harness sits in the checkout, as the script does, and does not dirty it.
    (repo / ".git" / "info" / "exclude").write_text("harness.sh\n", encoding="utf-8")
    for name in (*NEVER_FROM_A_BRANCH, "config/prod/app.env", "notes.txt"):
        commit_file(repo, name, f"{name} of main\n")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "-u", "origin", "main")
    return repo


def branch_repo(folder: Path) -> Path:
    """``make_repo``, checked out on ``BRANCH``, pushed."""
    repo = make_repo(folder)
    git(repo, "switch", "-q", "-c", BRANCH)
    commit_file(repo, "notes.txt", "a harmless change\n")
    git(repo, "push", "-q", "-u", "origin", BRANCH)
    return repo


def run(cwd: Path, call: str, *args: str, answers: str = "", env: dict[str, str] | None = None):
    """The functions of the script, then ``call``, from a file in ``cwd``."""
    program = cwd / "harness.sh"
    program.write_text(library() + call + "\n", encoding="utf-8")
    return subprocess.run(
        ["bash", str(program), *args], cwd=cwd, env={**git_env(), **(env or {})},
        input=answers, capture_output=True, text=True, check=False, timeout=60,
    )


def assert_stopped(result: subprocess.CompletedProcess, message: str) -> None:
    assert result.returncode == 1, result.stdout
    assert result.stderr.splitlines()[-1] == f"deploy: {message}"
    assert "passed" not in result.stdout


# ------------------------------------------------ the script as a whole


def test_script_is_executable_and_parses_with_the_bash_of_macos():
    assert SCRIPT.stat().st_mode & 0o111
    assert script_text().startswith("#!/usr/bin/env bash\n")
    result = subprocess.run(["/bin/bash", "-n", str(SCRIPT)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert not (REPO_ROOT / "gcp-deploy.sh").exists() and not (REPO_ROOT / "pipeline-deploy.sh").exists()


def test_the_script_sets_no_setting_and_no_grant():
    text = code()
    for flag in (
        "--set-env-vars", "--update-env-vars", "--set-secrets", "--clear-secrets", "--memory", "--cpu",
        "--concurrency", "--timeout=", "--ingress", "--allow-unauthenticated", "--no-allow-unauthenticated",
        "--clear-base-image", "iam-policy-binding", "--iap", "run deploy",
    ):
        assert flag not in text, flag
    assert not re.search(r"--(max|min)(-instances)?[= ]", text)
    # The one account the script names is the one of the builds of agents' mode.
    assert text.count("--service-account") == 1
    assert "--service-account " in function_body("step_build")
    update = command("gcloud run services update ")
    assert re.findall(r"--[a-z-]+", update) == ["--image", "--region", "--project"]
    workflow = command("gcloud workflows deploy ")
    assert re.findall(r"--[a-z-]+", workflow) == ["--source", "--location", "--project", "--labels"]


def test_the_steps_run_in_their_order():
    main = code()[code().index("main() {") :]
    names = [
        "step_terminal", "step_checkout", "read_config", "step_commit", "step_confirm", "read_setup",
        "step_account", "step_settings", "step_build", "step_deploy", "step_files", "step_checks", "step_result",
    ]
    places = [main.index(f"  {name}") for name in names]
    assert places == sorted(places)


def test_the_parts_of_the_script_are_the_steps_of_the_workflow():
    workflow = (REPO_ROOT / "src" / "linkcast" / "pipeline" / "workflow.yaml").read_text(encoding="utf-8")
    assert f"step_list: [{', '.join(STEPS)}]" in workflow
    parts = re.search(r'^ALL_PARTS="(.*)"$', code(), flags=re.MULTILINE).group(1).split()
    assert [part for part in parts if part.startswith("step:")] == [f"step:{step}" for step in STEPS]


def test_the_script_never_logs_in_or_out_and_keeps_the_api():
    text = script_text()
    assert "gcloud auth login" not in text and "application-default" not in text
    assert "gcloud auth revoke" not in text
    assert re.findall(r"gcloud config \w+ \S+", text) == ["gcloud config get auth/impersonate_service_account"]
    assert "gcloud services disable" not in code() and "gcloud services list" not in code()
    assert "run-sources" not in code()


def test_files_are_read_as_data_and_never_sourced():
    text = code()
    assert "setup.sh" not in text
    assert re.findall(r"^\s*(?:source|\.)\s+(\S+)", text, flags=re.MULTILINE) == ["scripts/read-env.sh"]
    assert not re.search(r"\beval\b", text)


def test_secrets_are_never_printed_or_written():
    text = code()
    assert text.index("unset FEED_TOKEN SERVICE_URL") < text.index('SERVICE_URL=""') < text.index("main() {")
    for line in re.sub(r"\\\n\s*", " ", text).splitlines():
        assert not re.search(r"\b(echo|say|die|fail)\b[^\n]*\$\{?(FEED_TOKEN|SERVICE_URL)\b", line), line
    assert not re.search(r"\bexport\s+(FEED_TOKEN|SERVICE_URL)\b", text)
    assert not re.search(r"curl [^\n]*\$\{?(FEED_TOKEN|SERVICE_URL)", text)
    for line in text.splitlines():
        if re.search(r"\| curl\b|\bcurl -", line):
            assert "-o /dev/null" in line or "| grep -q" in line, line


def test_git_runs_without_hooks_and_fsmonitor():
    text = code()
    wrapper = re.search(r"^git\(\) \{(.*)\}$", text, flags=re.MULTILINE).group(1)
    assert "command git -c core.hooksPath=/dev/null -c core.fsmonitor=false" in wrapper
    assert text.count("command git") == 1
    assert "type -P" in function_body("step_terminal")


def test_script_has_no_real_identifier(monkeypatch):
    # The Cloud Build bucket names are derived names of the same kind.
    monkeypatch.setattr(runbook, "BUCKET_FORMS", runbook.BUCKET_FORMS | {
        "${PROJECT_ID}_${REGION}_cloudbuild", "${PROJECT_NUMBER}-${REGION}-cloudbuild-logs", "${bucket}",
    })
    assert runbook.identifier_problems(script_text()) == []


def test_settings_have_the_deny_entries_and_no_allow():
    settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
    deny = settings["permissions"]["deny"]
    # Worker sessions run the script in agents' mode (#233): no entry names it.
    assert not [entry for entry in deny if "deploy.sh" in entry]
    # What a script runs is not matched; what a session types by hand is.
    for entry in ("Bash(gcloud * deploy*)", "Bash(gcloud * create*)", "Bash(gcloud * update*)"):
        assert entry in deny
    assert "Read(~/.config/gcloud-agents/**)" in deny
    for name in ("setup.sh", "gcp.env"):
        assert f"Read(**/{name})" in deny and f"Edit(**/{name})" in deny
    assert "allow" not in settings["permissions"]


# ------------------------------------------------ the arguments


def arguments(tmp_path: Path, agents: int, *args: str, env: dict[str, str] | None = None):
    call = (
        f'AGENTS={agents}\nparse_args "$@"\n'
        'printf "env=%s branch=%s tag=%s\\nsel=%s\\n" "$ENVIRONMENT" "$BRANCH" "$TAG" "$SEL"'
    )
    return run(tmp_path, call, *args, env=env)


ALL = "step:extraction step:rewrite step:audio step:mp3 step:feed workflow entry feed ui-api ui"


@pytest.mark.parametrize("agents, env", [(0, "dev"), (0, "prod"), (1, "dev")])
def test_with_no_part_everything_is_selected(agents, env, tmp_path):
    # A value of the shell is never used.
    result = arguments(tmp_path, agents, "--env", env, env={"BRANCH": BRANCH, "TAG": "prod-2026-01-01", "SEL": "feed"})
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"env={env} branch= tag=\nsel={ALL}\n"


def test_dev_takes_parts_in_any_order_and_deploys_them_in_its_own(tmp_path):
    result = arguments(tmp_path, 1, "--env", "dev", "ui", "step:mp3", "workflow", "ui")
    assert result.stdout.splitlines()[1] == "sel=step:mp3 workflow ui"
    result = arguments(tmp_path, 1, "--env", "dev", "--branch", BRANCH, "feed")
    assert result.stdout == f"env=dev branch={BRANCH} tag=\nsel=feed\n"
    result = arguments(tmp_path, 0, "--env", "dev", "--tag", "prod-2026-12-29-3", "entry")
    assert result.stdout == "env=dev branch= tag=prod-2026-12-29-3\nsel=entry\n"


@pytest.mark.parametrize("args", [
    [], ["--env"], ["dev"], ["--env", "test"], ["--env=dev"], ["--env", "dev", "digest-reader"],
    ["--env", "dev", "step:x"], ["--env", "dev", "feed entry"], ["--env", "dev", "workflow", "--branch", BRANCH],
    ["--env", "dev", "--branch", BRANCH, "--tag", "prod-2026-01-01"],
    *[["--env", "dev", "--branch", name] for name in ("", "-x", "--upload-pack=x", ".x", "a b", "a;b", "a:b", "a$b")],
])
def test_wrong_arguments_get_the_usage(args, tmp_path):
    result = arguments(tmp_path, 1, *args)
    assert result.returncode == 1 and result.stdout == ""
    assert result.stderr.startswith("deploy: usage: ./deploy.sh --env prod")


def test_prod_refuses_parts_and_a_branch(tmp_path):
    message = "prod is always deployed complete: give no part"
    assert_stopped(arguments(tmp_path, 0, "--env", "prod", "feed"), message)
    assert_stopped(arguments(tmp_path, 0, "--env", "prod", "--tag", "prod-2026-01-01", "workflow"), message)
    for env in ("dev", "prod"):
        assert_stopped(
            arguments(tmp_path, 0, "--env", env, "--branch", BRANCH), "--branch is for a worker session, for dev only"
        )


def test_agents_mode_refuses_prod(tmp_path):
    for args in ([], ["--branch", BRANCH], ["--tag", "prod-2026-01-01"]):
        assert_stopped(arguments(tmp_path, 1, "--env", "prod", *args), "agents' mode deploys dev only")


@pytest.mark.parametrize("tag", [
    "", "main", "v1", "prod", "prod-2026-1-1", "prod-2026-12-29-", "prod-2026-12-29x", "dev-2026-12-29",
    "prod-2026-12-29^{}", "-prod-2026-12-29",
])
def test_a_malformed_tag_is_refused(tag, tmp_path):
    result = arguments(tmp_path, 0, "--env", "prod", "--tag", tag)
    assert_stopped(result, "--tag takes a tag such as prod-YYYY-MM-DD")


@pytest.mark.parametrize("name", ["CLAUDECODE", "AGENT_GH_LOGIN"])
def test_a_claude_shell_without_a_role_is_refused(name, tmp_path):
    env = {"AGENT_ROLE": "", "CLAUDECODE": "", "AGENT_GH_LOGIN": "", name: "1"}
    result = run(tmp_path, 'step_terminal "$@"', "--env", "dev", env=env)
    assert_stopped(result, "refusing to run inside a Claude Code shell or a session preset")


def test_the_role_chooses_agents_mode_and_the_maintainer_needs_a_terminal(tmp_path):
    result = run(tmp_path, 'step_terminal "$@"; echo "agents=$AGENTS"', "--env", "dev", env={"AGENT_ROLE": "x"})
    assert result.returncode == 0 and "agents=1" in result.stdout, result.stderr
    env = {"AGENT_ROLE": "", "CLAUDECODE": "", "AGENT_GH_LOGIN": ""}
    result = run(tmp_path, 'step_terminal "$@"', "--env", "dev", env=env)
    assert_stopped(result, "refusing to run without a terminal")


# ------------------------------------------------ the typed words


ASK = "Type deploy to continue, or press Enter to cancel: "


def confirmation(tmp_path: Path, answers: str, agents: int = 0, after: str = "echo continued"):
    call = f"AGENTS={agents}; ENVIRONMENT=dev; SEL=feed; COMMIT=c\ntrap on_exit EXIT\nstep_confirm\n{after}"
    return run(tmp_path, call, answers=answers)


def test_the_word_is_asked_again_and_enter_cancels_without_failed(tmp_path):
    asked = confirmation(tmp_path, "yes\ndeploy\n")
    assert asked.returncode == 0, asked.stderr
    assert asked.stdout.count(ASK) == 2 and "That is not deploy" in asked.stdout and "continued" in asked.stdout
    for answers in ("\n", "", "dep"):
        cancelled = confirmation(tmp_path, answers)
        assert cancelled.returncode == 1, answers
        assert "Cancelled: nothing has changed." in cancelled.stdout
        assert "continued" not in cancelled.stdout and "FAILED" not in cancelled.stderr


def test_agents_mode_asks_nothing_and_a_failure_names_the_step(tmp_path):
    agents = confirmation(tmp_path, "", agents=1)
    assert agents.returncode == 0 and "Type" not in agents.stdout and "continued" in agents.stdout
    failed = confirmation(tmp_path, "deploy\n", after="STEP=build; exit 3")
    assert failed.returncode == 3
    assert "FAILED at step: build (exit code 3)" in failed.stderr


# ------------------------------------------------ the checkout


def checkout(repo: Path, *args: str):
    """parse_args and step_checkout in agents' mode, started outside ``repo``."""
    program = repo / "harness.sh"
    program.write_text(library() + 'AGENTS=1\nparse_args "$@"\nstep_checkout "$@"\necho passed\n', encoding="utf-8")
    return subprocess.run(
        ["bash", str(program), *args], cwd=repo.parent, env=git_env(), capture_output=True, text=True,
        check=False, timeout=60,
    )


def test_a_pushed_branch_passes_also_detached_and_its_commit_is_printed(tmp_path):
    repo = branch_repo(tmp_path)
    line = f"Deploying the branch {BRANCH} at commit {git(repo, 'rev-parse', '--short=12', 'HEAD')}, not origin/main"
    for _ in range(2):
        result = checkout(repo, "--env", "dev", "--branch", BRANCH)
        assert result.returncode == 0, result.stderr
        assert line in result.stdout.splitlines() and "passed" in result.stdout
        git(repo, "switch", "-q", "--detach", f"origin/{BRANCH}")


def test_a_branch_is_refused_when_the_checkout_is_not_the_pushed_one(tmp_path):
    repo = branch_repo(tmp_path)
    args = ("--env", "dev", "--branch", BRANCH)
    (repo / "new.txt").write_text("untracked\n", encoding="utf-8")
    assert_stopped(checkout(repo, *args), "the working tree is not clean (untracked files included)")
    (repo / "new.txt").unlink()
    result = checkout(repo, "--env", "dev", "--branch", "issue/2/impl-1")
    assert_stopped(result, "branch issue/2/impl-1 is not on origin")
    commit_file(repo, "notes.txt", "not pushed\n")
    assert_stopped(checkout(repo, *args), f"HEAD is not the pushed commit of {BRANCH}")
    git(repo, "push", "-q")
    git(repo, "switch", "-q", "main")
    commit_file(repo, "newer.txt", "newer\n")
    git(repo, "push", "-q")
    git(repo, "switch", "-q", BRANCH)
    assert_stopped(checkout(repo, *args), f"{BRANCH} does not hold the latest origin/main")
    git(repo, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    assert_stopped(checkout(repo, *args), "could not fetch origin")


@pytest.mark.parametrize("name", NEVER_FROM_A_BRANCH)
def test_a_branch_that_changes_the_script_or_the_settings_is_refused(name, tmp_path):
    repo = branch_repo(tmp_path)
    commit_file(repo, name, "changed on the branch\n")
    git(repo, "push", "-q")
    result = checkout(repo, "--env", "dev", "--branch", BRANCH)
    assert_stopped(result, f"never deployed from a branch: {name}")


def test_without_a_branch_only_origin_main_passes(tmp_path):
    repo = branch_repo(tmp_path)
    assert_stopped(checkout(repo, "--env", "dev"), "HEAD is not origin/main")
    git(repo, "switch", "-q", "main")
    result = checkout(repo, "--env", "dev")
    assert result.returncode == 0 and "passed" in result.stdout, result.stderr


def test_the_maintainer_runs_the_pulled_copy_and_agents_never_switch():
    body = function_body("step_checkout")
    assert body.index("git pull --ff-only") < body.index('exec bash "$root/deploy.sh" "$@"')
    agents = body[body.index("if scoped; then") :].split("\n  fi\n", 1)[0]
    for text in (agents, function_body("check_branch")):
        assert "git switch" not in text and "git pull" not in text and "exec bash" not in text
    assert "DEPLOY_PULLED_AT" not in function_body("step_confirm")


# ------------------------------------------------ a tag


TAG = "prod-2026-01-01"


def tagged_repo(tmp_path: Path, *changed: str) -> tuple[Path, str]:
    """``main`` with ``TAG`` on its first state, then a commit for each changed file."""
    repo = make_repo(tmp_path)
    commit = git(repo, "rev-parse", "HEAD")
    git(repo, "push", "-q", "origin", f"HEAD:refs/tags/{TAG}")
    for name in ("notes.txt", *changed):
        commit_file(repo, name, "newer\n")
    git(repo, "push", "-q", "origin", "main")
    return repo, commit


def commit_of(repo: Path, agents: int, tag: str = TAG, env: str = "dev", answers: str = ""):
    call = f'AGENTS={agents}; ENVIRONMENT={env}; TAG={tag}; step_commit; echo "sha=$DEPLOY_SHA passed"'
    return run(repo, call, answers=answers)


@pytest.mark.parametrize("agents", [0, 1])
def test_a_tag_on_main_gives_its_commit(agents, tmp_path):
    repo, commit = tagged_repo(tmp_path)
    # A local tag of the same name is not trusted.
    git(repo, "tag", TAG, "HEAD")
    result = commit_of(repo, agents)
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"sha={commit} passed\n"


def test_without_a_tag_head_is_deployed(tmp_path):
    repo, _ = tagged_repo(tmp_path)
    result = commit_of(repo, 0, tag="")
    assert result.stdout == f"sha={git(repo, 'rev-parse', 'HEAD')} passed\n"


def test_a_missing_tag_and_a_tag_outside_main_are_refused(tmp_path):
    repo = branch_repo(tmp_path)
    git(repo, "push", "-q", "origin", f"HEAD:refs/tags/{TAG}")
    git(repo, "switch", "-q", "main")
    assert_stopped(commit_of(repo, 0), f"the commit of {TAG} is not on main")
    assert_stopped(commit_of(repo, 0, tag="prod-2025-01-01"), "could not fetch the tag prod-2025-01-01 from origin")


@pytest.mark.parametrize("env, changed", [
    ("dev", "config/dev/app.env"),
    ("prod", "config/prod/app.env"),
    ("dev", "infra/terraform/services/main.tf"),
    ("dev", "infra/terraform/services-dev/main.tf"),
])
def test_the_maintainer_confirms_the_settings_that_changed_after_the_tag(env, changed, tmp_path):
    repo, _ = tagged_repo(tmp_path, changed)
    applied = commit_of(repo, 0, env=env, answers="applied\n")
    assert applied.returncode == 0, applied.stderr
    assert changed in applied.stdout.splitlines() and "Type applied" in applied.stdout
    assert f"./terraform.sh --env {env} services apply from the tag" in applied.stdout
    cancelled = commit_of(repo, 0, env=env, answers="\n")
    assert cancelled.returncode == 1 and "Cancelled: nothing has changed." in cancelled.stdout
    assert "passed" not in cancelled.stdout


def test_agents_mode_prints_the_changed_settings_and_goes_on(tmp_path):
    repo, _ = tagged_repo(tmp_path, "config/dev/app.env")
    result = commit_of(repo, 1)
    assert result.returncode == 0, result.stderr
    assert "config/dev/app.env" in result.stdout.splitlines() and "Type applied" not in result.stdout


def test_the_settings_of_another_environment_do_not_count(tmp_path):
    repo, _ = tagged_repo(tmp_path, "config/prod/app.env")
    result = commit_of(repo, 0)
    assert result.returncode == 0 and "settings changed" not in result.stdout


# ------------------------------------------------ build, deploy and checks


FAKE_GCLOUD = r"""#!/bin/bash
printf '%s\n' "$*" >> "$STATE/gcloud.log"
name=$4
case "$*" in
  "artifacts docker images describe"*)
    case "${REGISTRY:-}" in
      has) exit 0 ;;
      denied) echo "ERROR: PERMISSION_DENIED" >&2; exit 1 ;;
      *) echo "ERROR: (gcloud.artifacts.docker.images.describe) Image not found." >&2; exit 1 ;;
    esac ;;
  "builds submit"*) [[ ${BUILD_FAILS:-} ]] && { seq 1 50; exit 1; } ;;
  "run services update "*) image=${5#--image=}; printf '%s' "$image" > "$STATE/$name" ;;
  "run services describe "*"containers[0].image"*) cat "$STATE/$name" 2>/dev/null ;;
  "run services describe "*"status.traffic"*) printf '%s-001\t%s\n' "$name" "${PERCENT:-100}" ;;
  "run services describe "*"RevisionName"*) echo "$name-001" ;;
  "run services describe "*"status.url"*) echo "https://$name.example.invalid" ;;
  "workflows describe "*"labels.commit"*) [[ ${LABEL_FAILS:-} ]] && exit 1; cat "$STATE/label" 2>/dev/null ;;
  "workflows describe "*) echo ACTIVE ;;
  "workflows deploy "*) args="$*"; label=${args##*--labels=commit=}; printf '%s' "$label" > "$STATE/label" ;;
  "projects describe"*) echo 123456789012 ;;
  "secrets versions list"*) [[ ${LIST_FAILS:-} ]] && exit 1; printf '%s' "${VERSIONS:-}" ;;
  "secrets versions access"*) printf 'tok-fake' ;;
  "storage cp --no-clobber"*)
    target="$STATE/bucket-${5##*/}"
    [[ -e $target ]] || cp "$4" "$target" ;;
  "storage ls"*) exit 1 ;;
  "config get"*) echo "${IMPERSONATED:-}" ;;
  "auth list"*) echo "${ACCOUNTS:-}" ;;
esac
exit 0
"""
# 401 for the wrong bearer token, 404 for the addresses of the feed, 403 with no sign-in.
FAKE_CURL = r"""#!/bin/bash
printf '%s\n' "$*" >> "$STATE/curl.log"
case "$*" in
  *"Bearer wrong-token"*) printf '%s' "${ENTRY_CODE:-401}" ;;
  *"--config -"*) cat >/dev/null; printf 404 ;;
  *) [[ ${CURL_FAILS:-} ]] && exit 7; printf '%s' "${PAGE_CODE:-403}" ;;
esac
"""


def cloud(tmp_path: Path, call: str, agents: int = 1, parts: str = "", env_name: str = "dev", **env):
    """``call`` with a fake gcloud and curl, after the arguments ``parts``, in a small repository."""
    shims, state, repo = tmp_path / "shims", tmp_path / "state", tmp_path / "repo"
    for folder in (shims, state, state / "logs", state / "src", repo):
        folder.mkdir(exist_ok=True)
    for name, body in (("gcloud", FAKE_GCLOUD), ("curl", FAKE_CURL)):
        (shims / name).write_text(body)
        (shims / name).chmod(0o755)
    if not (repo / ".git").exists():
        git(repo, "init", "-q", "-b", "main")
        for name in ("assets/cover-art/linkcast-cover-3000.png", "infra/test-episode.mp3"):
            commit_file(repo, name, name)
    variables = (
        f"AGENTS={agents}; parse_args --env {env_name} {parts}\n"
        "PROJECT_ID=p REGION=r BUCKET_NAME=b PIPELINE_BUCKET=pb AGENT_SA=agent RELEASE_SA=release FEED_TOKEN_SECRET=feed-token\n"
        'IMAGE_REPO=repo/linkcast COMMIT=abc123 DEPLOY_SHA=$(git rev-parse HEAD)\n'
        f'WORK="{state}" LOGDIR="{state / "logs"}" SRC="{state / "src"}"\n'
    )
    return run(
        repo, variables + call,
        env={"PATH": f"{shims}:{os.environ['PATH']}", "STATE": str(state), **env},
    )


def calls(tmp_path: Path, start: str = "") -> list[str]:
    log = tmp_path / "state" / "gcloud.log"
    lines = log.read_text().splitlines() if log.exists() else []
    return [line for line in lines if line.startswith(start)]


RUN = "step_build; step_deploy; step_files; step_checks"


def updated(tmp_path: Path) -> list[tuple[str, str]]:
    return [(line.split()[3], line.split()[4]) for line in calls(tmp_path, "run services update ")]


def test_a_complete_run_builds_five_images_and_updates_every_service_and_the_workflow(tmp_path):
    result = cloud(tmp_path, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    builds = calls(tmp_path, "builds submit")
    assert len(builds) == 5
    for name in ("linkcast", "linkcast-pipeline", "linkcast-entry", "linkcast-ui-api", "linkcast-ui"):
        assert sum(bool(re.search(rf"repo/linkcast/{name}:abc123(?![-\w])", line)) for line in builds) == 1, name
    assert all("--service-account projects/p/serviceAccounts/agent@" in line for line in builds)
    assert all("--gcs-log-dir gs://pb/dev/build/logs" in line for line in builds)
    services = [f"linkcast-step-{step}-dev" for step in STEPS]
    services += [f"linkcast-{part}-dev" for part in ("entry", "feed", "ui-api", "ui")]
    assert [name for name, _ in updated(tmp_path)] == services
    images = dict(updated(tmp_path))
    assert images["linkcast-step-mp3-dev"] == "--image=repo/linkcast/linkcast-pipeline:abc123"
    assert images["linkcast-feed-dev"] == "--image=repo/linkcast/linkcast:abc123"
    log = calls(tmp_path)
    workflow = next(i for i, line in enumerate(log) if line.startswith("workflows deploy linkcast-episode-dev"))
    places = [next(i for i, line in enumerate(log) if line.startswith(f"run services update {name} ")) for name in services]
    assert places[4] < workflow < places[5]
    assert "--labels=commit=abc123" in log[workflow]
    # Agents' mode: no API, no file, no secret.
    for start in ("services enable", "projects", "storage", "secrets"):
        assert calls(tmp_path, start) == [], start
    assert "FAILED" not in result.stdout
    assert "example.invalid" not in result.stdout


def test_one_part_builds_and_updates_only_that(tmp_path):
    result = cloud(tmp_path, RUN, parts="step:mp3")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(calls(tmp_path, "builds submit")) == 1
    assert [name for name, _ in updated(tmp_path)] == ["linkcast-step-mp3-dev"]
    assert calls(tmp_path, "workflows") == []


def test_the_maintainers_complete_run_enables_the_api_and_uploads_the_missing_files(tmp_path):
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "bucket-linkcast-cover-v1.png").write_text("mine")
    result = cloud(tmp_path, RUN, agents=0, env_name="prod")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(calls(tmp_path, "services enable cloudbuild.googleapis.com")) == 1
    assert all("--service-account" not in line for line in calls(tmp_path, "builds submit"))
    assert (tmp_path / "state" / "bucket-linkcast-cover-v1.png").read_text() == "mine"
    assert (tmp_path / "state" / "bucket-test-episode.mp3").exists()
    assert all("gs://b/prod/" in line for line in calls(tmp_path, "storage cp"))
    # No user yet: no version of the secret, so no check with the token.
    assert "no enabled version" in result.stdout and calls(tmp_path, "secrets versions access") == []
    # The number of every progress line fits the total.
    numbers = re.findall(r"^\[(\d+)/(\d+) ", result.stdout, flags=re.MULTILINE)
    assert [int(n) for n, _ in numbers] == list(range(1, len(numbers) + 1))
    assert int(numbers[-1][1]) == len(numbers) + 1  # the cleanup, from the trap


def test_an_image_in_the_registry_is_not_built_again(tmp_path):
    result = cloud(tmp_path, RUN, agents=0, REGISTRY="has")
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls(tmp_path, "builds") == [] and calls(tmp_path, "services enable") == []
    assert len(calls(tmp_path, "run services update ")) == 9
    assert "is already in the registry" in result.stdout


def test_another_error_of_the_registry_stops_before_any_build_or_deploy(tmp_path):
    result = cloud(tmp_path, RUN, REGISTRY="denied")
    assert_stopped(result, "could not ask the registry for the image linkcast-pipeline")
    assert calls(tmp_path) == [calls(tmp_path, "artifacts")[0]]


@pytest.mark.parametrize("env, message", [
    ({"PERCENT": "0"}, "gcloud run services update-traffic linkcast-entry-dev --to-latest"),
    ({"ENTRY_CODE": "404"}, "linkcast-entry-dev answers a wrong token with 404, not 401"),
    ({"PAGE_CODE": "200"}, "linkcast-ui-dev answers a request with no sign-in"),
])
def test_a_failed_check_fails_the_run_after_every_check(env, message, tmp_path):
    result = cloud(tmp_path, RUN, REGISTRY="has", parts="entry ui", **env)
    assert result.returncode == 1
    assert message in result.stdout and result.stderr.endswith("deploy: a check failed\n")
    # The page is checked also when the entry failed, and the other way round.
    assert "linkcast-ui-dev" in result.stdout and "linkcast-entry-dev" in result.stdout


@pytest.mark.parametrize("part, name, path", [
    ("step:mp3", "linkcast-step-mp3-dev", "/"),
    ("ui-api", "linkcast-ui-api-dev", "/links"),
])
@pytest.mark.parametrize("env, message", [
    ({}, None),
    ({"PAGE_CODE": "200"}, "{} answers a request with no sign-in with 200, not 403"),
    ({"PAGE_CODE": "404"}, "{} answers a request with no sign-in with 404, not 403"),
    ({"CURL_FAILS": "1"}, "could not call {}"),
])
def test_a_private_service_refuses_no_sign_in_with_403_only(part, name, path, env, message, tmp_path):
    result = cloud(tmp_path, RUN, REGISTRY="has", parts=part, **env)
    if message is None:
        assert result.returncode == 0, result.stdout + result.stderr
        assert f"{name} refuses a request with no sign-in (403)" in result.stdout
    else:
        assert result.returncode == 1
        assert message.format(name) in result.stdout
    # A plain GET with no credential.
    (call,) = (tmp_path / "state" / "curl.log").read_text().splitlines()
    assert call.endswith(f"https://{name}.example.invalid{path}")
    assert not re.search(r"Authorization|--config|-X |--data| -d ", call)


def test_a_service_with_another_image_or_a_workflow_with_another_label_fails(tmp_path):
    call = "step_build; step_deploy; printf other > \"$STATE/linkcast-entry-dev\"; printf old > \"$STATE/label\"; step_checks"
    result = cloud(tmp_path, call, REGISTRY="has", parts="entry workflow")
    assert result.returncode == 1
    assert "linkcast-entry-dev does not have the image of commit abc123" in result.stdout
    assert "the workflow does not have the label of commit abc123" in result.stdout


def test_a_secret_with_a_version_is_read_and_never_printed(tmp_path):
    result = cloud(tmp_path, 'read_feed_token; echo "with=$WITH_TOKEN"', agents=0, VERSIONS="1")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "with=1\n"
    assert "--filter=state=ENABLED" in calls(tmp_path)[0]
    result = cloud(tmp_path, "read_feed_token; echo passed", agents=0, LIST_FAILS="1")
    assert_stopped(result, "could not read the versions of the feed token secret")


@pytest.mark.parametrize("env, ok", [
    ({"IMPERSONATED": "agent@p.iam.gserviceaccount.com", "ACCOUNTS": "agents@example.com"}, True),
    ({"ACCOUNTS": "agents@example.com"}, False),
    ({"IMPERSONATED": "agent@p.iam.gserviceaccount.com", "ACCOUNTS": "owner@example.com"}, False),
    ({"IMPERSONATED": "agent@p.iam.gserviceaccount.com", "ACCOUNTS": "agents@example.com\nowner@example.com"}, False),
])
def test_agents_mode_needs_the_impersonation_and_its_account_alone(env, ok, tmp_path):
    result = cloud(tmp_path, "AGENT_GOOGLE_ACCOUNT=agents@example.com; step_account; echo passed", **env)
    assert (result.returncode == 0) == ok, result.stderr
    assert "example.com" not in result.stdout + result.stderr


def test_the_maintainer_refuses_adc_only_in_the_default_configuration(tmp_path):
    adc = tmp_path / "home" / ".config" / "gcloud" / "application_default_credentials.json"
    adc.parent.mkdir(parents=True)
    env = {"HOME": str(tmp_path / "home"), "ACCOUNTS": "owner@example.com"}
    assert cloud(tmp_path, "step_account; echo passed", agents=0, **env).returncode == 0
    adc.write_text("{}")
    result = cloud(tmp_path, "step_account; echo passed", agents=0, **env)
    assert result.returncode == 1 and "application default credentials exist" in result.stderr
    assert "CLOUDSDK_CONFIG" not in code()


@pytest.mark.parametrize("agents, built", [(0, 1), (0, 0), (1, 1)])
def test_the_cleanup_deletes_the_build_buckets_after_a_build_of_the_maintainer(agents, built, tmp_path):
    call = f"WORK=; BUILT={built}; PROJECT_NUMBER=123456789012; trap on_exit EXIT; CHANGING=1"
    result = cloud(tmp_path, call, agents=agents)
    assert result.returncode == 0, result.stderr
    listed = [line.split()[-1] for line in calls(tmp_path, "storage ls")]
    expected = ["gs://p_cloudbuild", "gs://p_r_cloudbuild", "gs://123456789012-r-cloudbuild-logs"]
    assert listed == (expected if built and not agents else [])
    assert "trap '' INT TERM HUP" in function_body("on_exit")


@pytest.mark.parametrize("value, cover", [("new-cover.png", "new-cover.png"), ("", "linkcast-cover-v1.png")])
def test_the_cover_of_the_checks_is_the_one_of_the_configuration(value, cover, tmp_path):
    # The check of status is replaced: it only prints the path it was given.
    call = f'COVER_FILE={value}; check_status() {{ echo "$4"; }}; check_feed linkcast-feed-dev'
    result = cloud(tmp_path, call, parts="feed")
    assert result.returncode == 0, result.stderr
    assert f"/feed/wrong-token/{cover}" in result.stdout.splitlines()


# ------------------------------------------------ unattended mode (#356)


NO_CLAUDE = {"AGENT_ROLE": "", "CLAUDECODE": "", "AGENT_GH_LOGIN": ""}
RELEASE = "step_settings; " + RUN


def unattended(
    tmp_path: Path, call: str = RELEASE, args: str = "", label: str | None = None, env_name: str = "dev", **env
):
    """``cloud`` in unattended mode; ``label`` is the one of the deployed workflow, HEAD by default."""
    cloud(tmp_path, ":")
    state = tmp_path / "state"
    (state / "label").write_text(git(tmp_path / "repo", "rev-parse", "--short=12", "HEAD") if label is None else label)
    (state / "gcloud.log").unlink(missing_ok=True)
    return cloud(tmp_path, call, agents=0, env_name=env_name, parts=f"--unattended {args}", **env)


def changes(tmp_path: Path) -> list[str]:
    return [line for start in ("builds", "run services update", "workflows deploy") for line in calls(tmp_path, start)]


@pytest.mark.parametrize("env_name", ["dev", "prod"])
def test_an_unattended_run_reads_no_secret_uploads_nothing_and_enables_no_api(env_name, tmp_path):
    result = unattended(tmp_path, env_name=env_name)
    assert result.returncode == 0, result.stdout + result.stderr
    builds = calls(tmp_path, "builds submit")
    assert len(builds) == 5
    for line in builds:
        assert "--service-account projects/p/serviceAccounts/release@p.iam.gserviceaccount.com" in line
        assert f"--gcs-source-staging-dir gs://pb/{env_name}/build/source" in line
        assert f"--gcs-log-dir gs://pb/{env_name}/build/logs" in line
    assert len(calls(tmp_path, "run services update ")) == 9
    for start in ("services enable", "projects", "storage", "secrets"):
        assert calls(tmp_path, start) == [], start
    assert "never read it" in result.stdout and "Type" not in result.stdout
    numbers = re.findall(r"^\[(\d+)/(\d+) ", result.stdout, flags=re.MULTILINE)
    assert int(numbers[-1][0]) == int(numbers[-1][1]) == len(numbers)


def test_an_unattended_run_needs_no_terminal_and_asks_nothing(tmp_path):
    result = run(tmp_path, 'step_terminal "$@"; echo "$UNATTENDED $AGENTS"', "--env", "prod", "--unattended", env=NO_CLAUDE)
    assert result.stdout == "1 0\n", result.stderr
    result = run(tmp_path, "UNATTENDED=1; ENVIRONMENT=dev; SEL=feed; step_confirm; echo continued")
    assert result.returncode == 0 and "continued" in result.stdout and "Type" not in result.stdout


@pytest.mark.parametrize("name", NO_CLAUDE)
def test_unattended_mode_is_refused_in_a_claude_shell(name, tmp_path):
    result = run(tmp_path, 'step_terminal "$@"', "--env", "dev", "--unattended", env={**NO_CLAUDE, name: "1"})
    assert_stopped(result, "refusing to run inside a Claude Code shell or a session preset")


def test_unattended_arguments(tmp_path):
    args = ("--env", "prod", "--unattended", "--settings-applied", "--tag", "prod-2026-01-01")
    result = run(tmp_path, 'parse_args "$@"; echo "$UNATTENDED $SETTINGS_APPLIED $TAG"; echo "$SEL"', *args)
    assert result.stdout == f"1 1 prod-2026-01-01\n{ALL}\n", result.stderr
    tag = arguments(tmp_path, 0, "--env", "prod", "--unattended", "--tag", "main")
    assert_stopped(tag, "--tag takes a tag such as prod-YYYY-MM-DD")
    for extra in (["feed"], ["--settings-applied", "workflow"]):
        result = arguments(tmp_path, 0, "--env", "dev", "--unattended", *extra)
        assert_stopped(result, "unattended mode is always complete: give no branch and no part")
    result = arguments(tmp_path, 0, "--env", "dev", "--unattended", "--branch", BRANCH)
    assert_stopped(result, "--branch is for a worker session, for dev only")
    # --settings-applied alone is not a flag of the script.
    result = arguments(tmp_path, 0, "--env", "dev", "--settings-applied")
    assert result.returncode == 1 and result.stderr.startswith("deploy: usage:")


def test_unattended_mode_takes_only_origin_main(tmp_path):
    repo = branch_repo(tmp_path)
    program = repo / "harness.sh"
    program.write_text(library() + 'parse_args "$@"\nstep_checkout "$@"\necho passed\n', encoding="utf-8")

    def release_checkout():
        return subprocess.run(
            ["bash", str(program), "--env", "prod", "--unattended"], cwd=repo, env=git_env(),
            capture_output=True, text=True, check=False, timeout=60,
        )

    assert_stopped(release_checkout(), "HEAD is not origin/main")
    git(repo, "switch", "-q", "main")
    result = release_checkout()
    assert result.returncode == 0 and "passed" in result.stdout, result.stderr


@pytest.mark.parametrize("accounts, ok", [
    ("release@p.iam.gserviceaccount.com", True),
    ("owner@example.com", False),
    ("", False),
])
def test_unattended_mode_needs_the_release_account(accounts, ok, tmp_path):
    result = unattended(tmp_path, "step_account; echo passed", ACCOUNTS=accounts)
    assert (result.returncode == 0) == ok, result.stderr
    assert "@" not in result.stdout + result.stderr
    assert calls(tmp_path, "config") == []


def change_setting(tmp_path: Path, name: str) -> str:
    """A deployed commit, then a commit that changes ``name``."""
    cloud(tmp_path, ":")
    deployed = git(tmp_path / "repo", "rev-parse", "--short=12", "HEAD")
    commit_file(tmp_path / "repo", name, "changed\n")
    return deployed


@pytest.mark.parametrize("name", [
    "config/dev/app.env", "infra/terraform/services/main.tf", "infra/terraform/services-dev/main.tf",
])
def test_changed_settings_stop_an_unattended_run_before_any_change(name, tmp_path):
    deployed = change_setting(tmp_path, name)
    result = unattended(tmp_path, label=deployed)
    assert result.returncode == 1
    assert name in result.stdout.splitlines()
    assert "terraform.sh --env dev services apply" in result.stderr and "_SETTINGS=applied" in result.stderr
    assert changes(tmp_path) == []
    result = unattended(tmp_path, label=deployed, args="--settings-applied")
    assert result.returncode == 0, result.stdout + result.stderr
    assert name in result.stdout.splitlines() and changes(tmp_path)


def test_other_changes_do_not_stop_an_unattended_run(tmp_path):
    deployed = change_setting(tmp_path, "config/prod/app.env")
    result = unattended(tmp_path, label=deployed)
    assert result.returncode == 0 and "settings" not in result.stdout, result.stdout + result.stderr


@pytest.mark.parametrize("label", ["", "abc123", "not a commit", "0123456789ab"])
def test_an_unknown_deployed_commit_stops_an_unattended_run(label, tmp_path):
    result = unattended(tmp_path, label=label)
    assert result.returncode == 1 and "The deployed commit is unknown" in result.stdout
    assert changes(tmp_path) == []
    result = unattended(tmp_path, label=label, args="--settings-applied")
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_workflow_that_cannot_be_read_is_an_error(tmp_path):
    result = unattended(tmp_path, args="--settings-applied", LABEL_FAILS="1")
    assert_stopped(result, "could not read the workflow linkcast-episode-dev")
    assert changes(tmp_path) == []


def test_the_other_modes_read_no_label_before_the_build(tmp_path):
    for agents in (0, 1):
        result = cloud(tmp_path, "step_settings; echo passed", agents=agents)
        assert result.returncode == 0 and result.stdout == "passed\n"
    assert calls(tmp_path) == []


def test_an_unattended_tag_run_neither_asks_nor_stops_on_the_tag(tmp_path):
    repo, commit = tagged_repo(tmp_path, "config/dev/app.env")
    result = run(repo, f'UNATTENDED=1; ENVIRONMENT=dev; TAG={TAG}; step_commit; echo "sha=$DEPLOY_SHA"')
    assert result.stdout == f"sha={commit}\n", result.stderr


def test_a_failed_unattended_run_prints_the_end_of_the_last_log(tmp_path):
    call = f'trap on_exit EXIT; {RELEASE}'
    result = unattended(tmp_path, call, BUILD_FAILS="1")
    assert result.returncode == 1
    lines = result.stderr.splitlines()
    assert "Last lines of build-linkcast-pipeline.log:" in lines
    assert lines[-40:] == [str(number) for number in range(11, 51)]
    assert "Logs kept in" not in result.stderr
    assert calls(tmp_path, "storage") == []


# ------------------------------------------------ the release link


def release(repo: Path, env: str = "prod", tag: str = ""):
    call = f'ENVIRONMENT={env}; TAG={tag}; COMMIT=c; DEPLOY_SHA=$(git rev-parse HEAD); step_result; echo passed'
    return run(repo, call)


def link(tag: str, sha: str) -> str:
    return f"Release: https://github.com/nuccio/linkcast/releases/new?tag={tag}&target={sha}&title={tag}"


def test_prod_ends_with_the_release_link_and_the_next_free_number(tmp_path):
    repo, _ = tagged_repo(tmp_path)
    sha = git(repo, "rev-parse", "HEAD")
    today = f"prod-{datetime.date.today():%Y-%m-%d}"
    first = release(repo)
    assert first.returncode == 0, first.stderr
    assert link(today, sha) in first.stdout.splitlines()
    assert "Publish it only after the check of prod (infra/prod-deploy.md)." in first.stdout
    old = git(repo, "rev-parse", "HEAD~1")
    for taken in (today, f"{today}-2"):
        git(repo, "push", "-q", "origin", f"{old}:refs/tags/{taken}")
    assert link(f"{today}-3", sha) in release(repo).stdout.splitlines()


def test_no_link_for_a_commit_that_has_a_tag_for_a_tag_run_or_for_dev(tmp_path):
    repo, _ = tagged_repo(tmp_path)
    for result in (release(repo, env="dev"), release(repo, tag=TAG)):
        assert result.returncode == 0 and "Release:" not in result.stdout
    git(repo, "push", "-q", "origin", "HEAD:refs/tags/prod-2025-05-05")
    result = release(repo)
    assert "already has a prod- tag" in result.stdout and "Release:" not in result.stdout


def test_a_link_that_cannot_be_computed_does_not_fail_the_deploy(tmp_path):
    repo, _ = tagged_repo(tmp_path)
    git(repo, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    result = release(repo)
    assert result.returncode == 0, result.stderr
    assert "No release link" in result.stdout and "passed" in result.stdout


# ------------------------------------------------ the deny entries of the local files


def matches_deny_pattern(pattern: str, path: str) -> bool:
    """Match a ``Read(**/name)`` style pattern, where ``**/`` is any folders or none."""
    glob = pattern[pattern.index("(") + 1 : -1]
    regex = re.escape(glob).replace(r"\*\*/", "(?:.*/)?").replace(r"\*", "[^/]*")
    return re.fullmatch(regex, path) is not None


@pytest.mark.parametrize(
    "pattern", ["Read(**/setup.sh)", "Edit(**/setup.sh)", "Read(**/gcp.env)", "Edit(**/gcp.env)"]
)
def test_setup_deny_entries_match_the_local_files_and_not_the_runbook(pattern):
    for tracked in ("infra/setup.md", "config/dev/gcp.example.env", "config/dev/app.env"):
        assert not matches_deny_pattern(pattern, tracked)
    name = "setup.sh" if "setup" in pattern else "gcp.env"
    for path in (name, f"infra/{name}", f"config/prod/{name}"):
        assert matches_deny_pattern(pattern, path)


def test_gcp_env_falls_back_to_the_main_checkout_in_a_worktree():
    assert 'read_gcp_env "$PWD" "$ENVIRONMENT"' in function_body("read_setup")
    body = READER.read_text(encoding="utf-8")
    body = body[body.index("read_gcp_env() {") :]
    assert "rev-parse --path-format=absolute --git-common-dir" in body
    assert body.index("if [[ ! -f $path ]]; then") < body.index("git -C")

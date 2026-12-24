"""Checks on ``website-deploy.sh`` (#295).

A copy of the script and of its reader of the project files runs in a temporary
folder, with fake ``git``, ``python3``, ``curl`` and ``firebase``, a ``PATH``
that cannot reach the real Firebase CLI and none of the variables of a Claude
session. The script of the checkout is never run.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "website-deploy.sh"
PROJECT = "example-project-id"
SHA = "0123456789abcdef0123456789abcdef01234567"

GIT = """#!/bin/bash
while [[ $1 == -c ]]; do shift 2; done
echo "git $*" >>"$CALLS"
case "$*" in
  "fetch origin") exit "$FETCH_RC" ;;
  "branch --show-current") echo "$BRANCH" ;;
  "status --porcelain") printf '%s' "$DIRTY"; exit "$STATUS_RC" ;;
  "rev-parse HEAD") echo "$HEAD_SHA" ;;
  "rev-parse origin/main") echo "$ORIGIN_SHA" ;;
  *) exit 99 ;;
esac
"""
# Both streams carry the project id, as the real CLI may.
FIREBASE = """#!/bin/bash
echo "firebase $* in $(basename "$PWD")" >>"$CALLS"
echo "output about $SECRET_ID"
echo "error about $SECRET_ID" >&2
case $1 in
  projects:list) exit "$LOGIN_RC" ;;
  deploy) exit "$DEPLOY_RC" ;;
  *) exit 99 ;;
esac
"""
PYTHON = """#!/bin/bash
echo "python3 $*" >>"$CALLS"
echo "Written: website/dist"
exit "$BUILD_RC"
"""
CURL = """#!/bin/bash
echo "curl $*" >>"$CALLS"
printf '%s' "$HTTP_CODE"
exit "$CURL_RC"
"""


@pytest.fixture
def checkout(tmp_path):
    repo = tmp_path / "repo"
    for folder in ("scripts", "website", "config/prod"):
        (repo / folder).mkdir(parents=True)
    shutil.copy(SCRIPT, repo / "website-deploy.sh")
    shutil.copy(ROOT / "scripts" / "read-env.sh", repo / "scripts")
    (repo / "config" / "prod" / "gcp.env").write_text(f"PROJECT_ID={PROJECT}\n")
    fakes = tmp_path / "bin"
    fakes.mkdir()
    for name, text in (("git", GIT), ("firebase", FIREBASE), ("python3", PYTHON), ("curl", CURL)):
        (fakes / name).write_text(text)
        (fakes / name).chmod(0o755)
    (tmp_path / "tmp").mkdir()
    return tmp_path


def run(checkout: Path, *args: str, **variables: str):
    env = {
        "PATH": f"{checkout / 'bin'}:/usr/bin:/bin",
        "HOME": str(checkout),
        "TMPDIR": str(checkout / "tmp"),
        "CALLS": str(checkout / "calls"),
        "SECRET_ID": PROJECT,
        "BRANCH": "main",
        "DIRTY": "",
        "HEAD_SHA": SHA,
        "ORIGIN_SHA": SHA,
        "FETCH_RC": "0",
        "STATUS_RC": "0",
        "LOGIN_RC": "0",
        "BUILD_RC": "0",
        "DEPLOY_RC": "0",
        "HTTP_CODE": "200",
        "CURL_RC": "0",
        **variables,
    }
    result = subprocess.run(
        [str(checkout / "repo" / "website-deploy.sh"), *args],
        cwd=checkout, env=env, capture_output=True, text=True, timeout=30, check=False,
    )
    assert PROJECT not in result.stdout + result.stderr
    return result


def calls(checkout: Path) -> list[str]:
    path = checkout / "calls"
    return path.read_text().splitlines() if path.exists() else []


def published(checkout: Path) -> bool:
    return any(line.startswith("firebase deploy") for line in calls(checkout))


def test_the_script_is_executable():
    assert SCRIPT.stat().st_mode & 0o111


@pytest.mark.parametrize("name", ["CLAUDECODE", "AGENT_ROLE", "AGENT_GH_LOGIN"])
def test_it_refuses_a_claude_session(checkout, name):
    result = run(checkout, **{name: "1"})
    assert result.returncode == 1
    assert "refusing to run inside a Claude Code shell" in result.stderr
    assert not calls(checkout)


@pytest.mark.parametrize("args", [["--env", "prod"], ["--dry-run", "x"], ["dry-run"], [""]])
def test_it_refuses_any_other_argument(checkout, args):
    result = run(checkout, *args)
    assert result.returncode == 1
    assert "usage: ./website-deploy.sh [--dry-run]" in result.stderr
    assert not calls(checkout)


def test_a_missing_firebase_cli_says_how_to_install_it(checkout):
    (checkout / "bin" / "firebase").unlink()
    result = run(checkout)
    assert result.returncode == 1
    assert "brew install firebase-cli" in result.stderr
    assert not calls(checkout)


@pytest.mark.parametrize(
    ("variables", "message"),
    [
        ({"FETCH_RC": "1"}, "could not fetch origin"),
        ({"BRANCH": "feature"}, "not on main"),
        ({"BRANCH": ""}, "not on main"),
        ({"DIRTY": "?? new-file"}, "not clean"),
        ({"STATUS_RC": "1"}, "could not read the state"),
        ({"ORIGIN_SHA": "f" * 40}, "not the same commit as origin/main"),
    ],
)
@pytest.mark.parametrize("args", [[], ["--dry-run"]])
def test_it_stops_on_a_wrong_checkout(checkout, variables, message, args):
    result = run(checkout, *args, **variables)
    assert result.returncode == 1
    assert message in result.stderr
    assert not [line for line in calls(checkout) if not line.startswith("git ")]


def test_it_never_changes_the_checkout(checkout):
    assert run(checkout).returncode == 0
    commands = {line.split()[1] for line in calls(checkout) if line.startswith("git ")}
    assert commands == {"fetch", "branch", "status", "rev-parse"}


def test_a_missing_project_file_stops_before_firebase(checkout):
    (checkout / "repo" / "config" / "prod" / "gcp.env").unlink()
    result = run(checkout)
    assert result.returncode == 1
    assert "config/prod/gcp.env" in result.stderr
    assert not [line for line in calls(checkout) if line.startswith("firebase")]


def kept_log(checkout: Path, stderr: str) -> str:
    (log,) = (checkout / "tmp").glob("website-deploy.*/firebase.log")
    assert str(log) in stderr and "may hold the project id" in stderr
    assert log.stat().st_mode & 0o077 == 0
    return log.read_text()


def test_a_missing_login_says_to_log_in_by_hand(checkout):
    result = run(checkout, LOGIN_RC="1")
    assert result.returncode == 1
    assert "firebase login" in result.stderr
    assert PROJECT in kept_log(checkout, result.stderr)
    assert not published(checkout)
    assert not [line for line in calls(checkout) if line.startswith("firebase login")]


def test_a_dry_run_builds_and_publishes_nothing(checkout):
    result = run(checkout, "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "python3 website/build.py" in calls(checkout)
    assert "firebase projects:list --non-interactive in repo" in calls(checkout)
    assert not published(checkout)
    assert not [line for line in calls(checkout) if line.startswith("curl")]
    assert "nothing was published" in result.stdout
    assert not list((checkout / "tmp").iterdir())


def test_a_dry_run_fails_with_the_build(checkout):
    result = run(checkout, "--dry-run", BUILD_RC="1")
    assert result.returncode == 1
    assert "the build failed" in result.stderr
    # The login output, which names projects, does not stay behind.
    assert not list((checkout / "tmp").iterdir())


def test_a_deploy_publishes_checks_the_address_and_prints_the_commit(checkout):
    result = run(checkout)
    assert result.returncode == 0, result.stderr
    done = calls(checkout)
    deploy = f"firebase deploy --only hosting --project {PROJECT} --non-interactive in website"
    assert deploy in done
    # The build is the predeploy of firebase.json: the script does not repeat it.
    assert not [line for line in done if line.startswith("python3")]
    assert done[-1].startswith("curl ") and done[-1].endswith("https://linkcast.it/")
    assert f"Published commit: {SHA[:12]}" in result.stdout
    assert not list((checkout / "tmp").iterdir())


def test_a_failed_deploy_hides_the_output_and_keeps_it(checkout):
    result = run(checkout, DEPLOY_RC="1")
    assert result.returncode == 1
    assert "the build or the deploy failed" in result.stderr
    assert PROJECT in kept_log(checkout, result.stderr)
    assert "Published commit" not in result.stdout
    assert not [line for line in calls(checkout) if line.startswith("curl")]


@pytest.mark.parametrize(("variables", "got"), [({"HTTP_CODE": "404"}, "404"), ({"CURL_RC": "7"}, "curl-error")])
def test_an_address_that_does_not_answer_200_fails(checkout, variables, got):
    result = run(checkout, **variables)
    assert result.returncode == 1
    assert f"answered {got}" in result.stderr
    assert f"Published commit: {SHA[:12]}" in result.stdout

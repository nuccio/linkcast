"""Tests of ``scripts/feed-url.sh``, run with a fake ``gcloud`` and a fake ``pbcopy``.

Nothing here touches the real GCP project or the real clipboard: both tools are
shell shims in a temporary directory that record their arguments and input.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "feed-url.sh"
TOKEN = "t0ken-value-for-tests-0123456789-abcdef"
SERVICE_URL = "https://linkcast-feed-dev-abc123-ew.a.run.app"

FAKE_GCLOUD = r"""#!/bin/bash
printf '%s\n' "$*" >> "$SHIM_DIR/gcloud.log"
case "$*" in
  "run services describe "*)
    [ -n "${FAKE_DESCRIBE_FAIL-}" ] && exit 1
    printf '%s\n' "$FAKE_SERVICE_URL"
    ;;
  "secrets versions access "*)
    [ -n "${FAKE_SECRET_FAIL-}" ] && exit 1
    printf '%s\n' "$FAKE_TOKEN"
    ;;
  *) exit 2 ;;
esac
"""

FAKE_PBCOPY = r"""#!/bin/bash
printf '%s\n' "$*" >> "$SHIM_DIR/pbcopy.args"
cat > "$SHIM_DIR/clipboard"
"""


def tree_with_files(tmp_path, app=None, gcp=None):
    """A copy of the script and the reader with its own config folder; ``app`` and ``gcp`` are texts by environment."""
    tree = tmp_path / "tree"
    (tree / "scripts").mkdir(parents=True, exist_ok=True)
    for name in ("feed-url.sh", "read-env.sh"):
        shutil.copy(REPO_ROOT / "scripts" / name, tree / "scripts" / name)
    if app is None:
        app = {env: (REPO_ROOT / "config" / env / "app.env").read_text(encoding="utf-8") for env in ("dev", "prod")}
    if gcp is None:
        gcp = {env: f"PROJECT_ID=test-{env}-project\nREGION=europe-west1\n" for env in ("dev", "prod")}
    for file, texts in (("app.env", app), ("gcp.env", gcp)):
        for env, text in texts.items():
            (tree / "config" / env).mkdir(parents=True, exist_ok=True)
            (tree / "config" / env / file).write_text(text, encoding="utf-8")
    return tree / "scripts" / "feed-url.sh"


@pytest.fixture
def shims(tmp_path):
    directory = tmp_path / "shims"
    directory.mkdir()
    for name, text in (("gcloud", FAKE_GCLOUD), ("pbcopy", FAKE_PBCOPY)):
        path = directory / name
        path.write_text(text)
        path.chmod(0o755)
    tree_with_files(tmp_path)
    return directory


def run(shims, *args, extra_env=None, only_shims=False, bash_flags=(), script=None):
    env = {
        "PATH": str(shims) if only_shims else f"{shims}:{os.environ['PATH']}",
        "SHIM_DIR": str(shims),
        "FAKE_SERVICE_URL": SERVICE_URL,
        "FAKE_TOKEN": TOKEN,
    }
    env.update(extra_env or {})
    script = script or shims.parent / "tree" / "scripts" / "feed-url.sh"
    return subprocess.run(
        [shutil.which("bash"), *bash_flags, str(script), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


def clipboard(shims):
    return (shims / "clipboard").read_text()


def test_copies_the_feed_url_and_prints_neither_url_nor_token(shims):
    result = run(shims, "--env", "dev")

    assert result.returncode == 0, result.stderr
    assert clipboard(shims) == f"{SERVICE_URL}/feed/{TOKEN}/feed.xml"
    assert TOKEN not in result.stdout + result.stderr
    assert SERVICE_URL not in result.stdout + result.stderr
    assert "dev" in result.stdout


def test_asks_gcloud_for_the_service_and_secret_of_the_environment(shims):
    result = run(shims, "--env", "prod")

    assert result.returncode == 0, result.stderr
    calls = (shims / "gcloud.log").read_text().splitlines()
    assert (
        "run services describe linkcast-feed-prod --region europe-west1 "
        "--project test-prod-project --format=value(status.url)"
    ) in calls
    assert (
        "secrets versions access latest --secret=feed-token-prod "
        "--project test-prod-project"
    ) in calls


def test_the_token_is_on_no_command_line(shims):
    run(shims, "--env", "dev")

    logged = (shims / "gcloud.log").read_text() + (shims / "pbcopy.args").read_text()
    assert TOKEN not in logged


def test_a_trailing_slash_of_the_service_address_is_dropped(shims):
    run(shims, "--env", "dev", extra_env={"FAKE_SERVICE_URL": SERVICE_URL + "/"})

    assert clipboard(shims) == f"{SERVICE_URL}/feed/{TOKEN}/feed.xml"


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_the_custom_domain_of_the_file_replaces_the_address_of_cloud_run(tmp_path, shims, env):
    values = f"PROJECT_ID=test-{env}-project\nREGION=europe-west1\n"
    script = tree_with_files(tmp_path, gcp={env: values + 'FEED_DOMAIN="feed.example.com"\n'})

    result = run(shims, "--env", env, script=script, extra_env={"FEED_DOMAIN": "shell.example.com"})

    assert result.returncode == 0, result.stderr
    assert clipboard(shims) == f"https://feed.example.com/feed/{TOKEN}/feed.xml"
    assert TOKEN not in result.stdout + result.stderr
    # The address of Cloud Run is not needed.
    assert "run services describe" not in (shims / "gcloud.log").read_text()


@pytest.mark.parametrize("line", ["", 'FEED_DOMAIN=""\n'])
def test_without_a_domain_the_shell_cannot_give_one(tmp_path, shims, line):
    script = tree_with_files(tmp_path, gcp={"dev": f"PROJECT_ID=test-dev-project\nREGION=europe-west1\n{line}"})

    result = run(shims, "--env", "dev", script=script, extra_env={"FEED_DOMAIN": "shell.example.com"})

    assert result.returncode == 0, result.stderr
    assert clipboard(shims) == f"{SERVICE_URL}/feed/{TOKEN}/feed.xml"


def test_print_shows_the_url_on_request(shims):
    result = run(shims, "--env", "dev", "--print")

    assert result.returncode == 0, result.stderr
    assert f"{SERVICE_URL}/feed/{TOKEN}/feed.xml" in result.stdout
    assert clipboard(shims) == f"{SERVICE_URL}/feed/{TOKEN}/feed.xml"


@pytest.mark.parametrize(
    "args",
    [
        (), ("dev",), ("prod",), ("--env",), ("--env", "staging"), ("--bogus",),
        ("--env", "dev", "--env", "prod"), ("--env", "dev", "--print", "--print"), ("--env", "dev", "prod"),
    ],
)
def test_refuses_a_missing_or_unknown_env_and_the_old_form(shims, args):
    result = run(shims, *args, extra_env={"LINKCAST_ENV": "dev"})

    assert result.returncode != 0
    assert "usage: feed-url.sh --env dev|prod" in result.stderr
    assert not (shims / "clipboard").exists()
    assert not (shims / "gcloud.log").exists()


@pytest.mark.parametrize("env,other", [("dev", "prod"), ("prod", "dev")])
def test_the_files_of_env_win_over_the_shell(shims, env, other):
    shell = {
        "PROJECT_ID": f"test-{other}-project", "REGION": "other-region",
        "FEED_TOKEN_SECRET": f"feed-token-{other}", "LINKCAST_ENV": other,
    }

    result = run(shims, "--env", env, extra_env=shell)

    assert result.returncode == 0, result.stderr
    log = (shims / "gcloud.log").read_text()
    assert f"--secret=feed-token-{env} --project test-{env}-project" in log
    assert f"linkcast-feed-{env} --region europe-west1" in log
    assert other not in log


@pytest.mark.parametrize(
    "app,gcp,named",
    [
        ({}, None, "config/dev/app.env"),
        (None, {}, "config/dev/gcp.env"),
        ({"dev": "ENVIRONMENT=dev\n"}, None, "FEED_TOKEN_SECRET"),
        ({"dev": "ENVIRONMENT=dev\nFEED_TOKEN_SECRET=Feed_Token\n"}, None, "FEED_TOKEN_SECRET"),
        (None, {"dev": "REGION=europe-west1\n"}, "PROJECT_ID"),
        (None, {"dev": "PROJECT_ID=test-dev-project\n"}, "REGION"),
    ],
)
def test_a_missing_or_incomplete_file_stops_before_any_gcloud_call(tmp_path, shims, app, gcp, named):
    shutil.rmtree(tmp_path / "tree")
    script = tree_with_files(tmp_path, app=app, gcp=gcp)
    shell = {"PROJECT_ID": "test-shell-project", "REGION": "europe-west1", "FEED_TOKEN_SECRET": "feed-token-shell"}

    result = run(shims, "--env", "dev", script=script, extra_env=shell)

    assert result.returncode == 2
    assert named in result.stderr and "config/dev/" in result.stderr
    assert not (shims / "gcloud.log").exists()


@pytest.mark.parametrize("tool", ["gcloud", "pbcopy"])
def test_refuses_a_missing_tool(shims, tool):
    (shims / tool).unlink()

    result = run(shims, "--env", "dev", only_shims=True)

    assert result.returncode != 0
    assert tool in result.stderr


@pytest.mark.parametrize(
    ("extra_env", "text"),
    [
        ({"FAKE_DESCRIBE_FAIL": "1"}, "service address"),
        ({"FAKE_SECRET_FAIL": "1"}, "feed token"),
        ({"FAKE_SERVICE_URL": ""}, "service address"),
        ({"FAKE_TOKEN": ""}, "feed token"),
    ],
)
def test_reports_a_gcloud_failure_or_an_empty_value(shims, extra_env, text):
    result = run(shims, "--env", "dev", extra_env=extra_env)

    assert result.returncode != 0
    assert text in result.stderr
    assert not (shims / "clipboard").exists()
    assert TOKEN not in result.stdout + result.stderr


def test_a_trace_never_shows_the_token(shims):
    result = run(shims, "--env", "dev", "--print", bash_flags=("-x",))

    assert result.returncode == 0, result.stderr
    assert TOKEN not in result.stderr


def test_a_trace_never_shows_the_token(shims):
    result = run(shims, "--env", "dev", "--print", bash_flags=("-x",))

    assert result.returncode == 0, result.stderr
    assert TOKEN not in result.stderr

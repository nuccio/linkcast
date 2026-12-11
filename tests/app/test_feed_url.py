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


@pytest.fixture
def shims(tmp_path):
    directory = tmp_path / "shims"
    directory.mkdir()
    for name, text in (("gcloud", FAKE_GCLOUD), ("pbcopy", FAKE_PBCOPY)):
        path = directory / name
        path.write_text(text)
        path.chmod(0o755)
    return directory


def run(shims, *args, extra_env=None, only_shims=False, bash_flags=()):
    env = {
        "PATH": str(shims) if only_shims else f"{shims}:{os.environ['PATH']}",
        "SHIM_DIR": str(shims),
        "PROJECT_ID": "test-project",
        "REGION": "test-region",
        "FAKE_SERVICE_URL": SERVICE_URL,
        "FAKE_TOKEN": TOKEN,
    }
    env.update(extra_env or {})
    return subprocess.run(
        [shutil.which("bash"), *bash_flags, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


def clipboard(shims):
    return (shims / "clipboard").read_text()


def test_copies_the_feed_url_and_prints_neither_url_nor_token(shims):
    result = run(shims, "dev")

    assert result.returncode == 0, result.stderr
    assert clipboard(shims) == f"{SERVICE_URL}/feed/{TOKEN}/feed.xml"
    assert TOKEN not in result.stdout + result.stderr
    assert SERVICE_URL not in result.stdout + result.stderr
    assert "dev" in result.stdout


def test_asks_gcloud_for_the_service_and_secret_of_the_environment(shims):
    result = run(shims, "prod")

    assert result.returncode == 0, result.stderr
    calls = (shims / "gcloud.log").read_text().splitlines()
    assert (
        "run services describe linkcast-feed-prod --region test-region "
        "--project test-project --format=value(status.url)"
    ) in calls
    assert (
        "secrets versions access latest --secret=feed-token-prod "
        "--project test-project"
    ) in calls


def test_the_token_is_on_no_command_line(shims):
    run(shims, "dev")

    logged = (shims / "gcloud.log").read_text() + (shims / "pbcopy.args").read_text()
    assert TOKEN not in logged


def test_the_environment_defaults_to_dev_and_may_come_from_linkcast_env(shims):
    assert run(shims).returncode == 0
    assert "linkcast-feed-dev" in (shims / "gcloud.log").read_text()

    (shims / "gcloud.log").unlink()
    assert run(shims, extra_env={"LINKCAST_ENV": "prod"}).returncode == 0
    assert "linkcast-feed-prod" in (shims / "gcloud.log").read_text()


def test_the_argument_wins_over_linkcast_env(shims):
    assert run(shims, "dev", extra_env={"LINKCAST_ENV": "prod"}).returncode == 0
    assert "linkcast-feed-dev" in (shims / "gcloud.log").read_text()


def test_a_trailing_slash_of_the_service_address_is_dropped(shims):
    run(shims, "dev", extra_env={"FAKE_SERVICE_URL": SERVICE_URL + "/"})

    assert clipboard(shims) == f"{SERVICE_URL}/feed/{TOKEN}/feed.xml"


def test_print_shows_the_url_on_request(shims):
    result = run(shims, "dev", "--print")

    assert result.returncode == 0, result.stderr
    assert f"{SERVICE_URL}/feed/{TOKEN}/feed.xml" in result.stdout
    assert clipboard(shims) == f"{SERVICE_URL}/feed/{TOKEN}/feed.xml"


@pytest.mark.parametrize(
    "args",
    [("staging",), ("dev", "prod"), ("--bogus",), ("dev", "--print", "--print")],
)
def test_refuses_bad_arguments_and_copies_nothing(shims, args):
    result = run(shims, *args)

    assert result.returncode != 0
    assert "feed-url:" in result.stderr
    assert not (shims / "clipboard").exists()
    assert not (shims / "gcloud.log").exists()


def test_refuses_a_bad_linkcast_env(shims):
    result = run(shims, extra_env={"LINKCAST_ENV": "staging"})

    assert result.returncode != 0
    assert "dev or prod" in result.stderr


@pytest.mark.parametrize("variable", ["PROJECT_ID", "REGION"])
def test_refuses_a_missing_variable(shims, variable):
    result = run(shims, "dev", extra_env={variable: ""})

    assert result.returncode != 0
    assert variable in result.stderr
    assert not (shims / "clipboard").exists()


@pytest.mark.parametrize("tool", ["gcloud", "pbcopy"])
def test_refuses_a_missing_tool(shims, tool):
    (shims / tool).unlink()

    result = run(shims, "dev", only_shims=True)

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
    result = run(shims, "dev", extra_env=extra_env)

    assert result.returncode != 0
    assert text in result.stderr
    assert not (shims / "clipboard").exists()
    assert TOKEN not in result.stdout + result.stderr


def test_a_trace_never_shows_the_token(shims):
    result = run(shims, "dev", "--print", bash_flags=("-x",))

    assert result.returncode == 0, result.stderr
    assert TOKEN not in result.stderr

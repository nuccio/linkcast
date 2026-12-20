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


def tree_with_config(tmp_path, env, text):
    """A copy of the script with its own config folder, as the script finds it."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / "config").mkdir()
    copy = tmp_path / "scripts" / "feed-url.sh"
    shutil.copy(SCRIPT, copy)
    (tmp_path / "config" / f"{env}.env").write_text(text)
    return copy


def run_copy(shims, copy, *args, extra_env=None):
    env = {
        "PATH": f"{shims}:{os.environ['PATH']}",
        "SHIM_DIR": str(shims),
        "PROJECT_ID": "test-project",
        "REGION": "test-region",
        "FAKE_SERVICE_URL": SERVICE_URL,
        "FAKE_TOKEN": TOKEN,
    }
    env.update(extra_env or {})
    return subprocess.run(
        [shutil.which("bash"), str(copy), *args],
        capture_output=True, text=True, env=env, timeout=60, check=False,
    )


def test_the_secret_name_is_read_as_data_from_the_config_of_the_environment(shims, tmp_path):
    copy = tree_with_config(tmp_path, "dev", "ENVIRONMENT=dev\nFEED_TOKEN_SECRET=\"custom-secret-dev\"\n")
    result = run_copy(shims, copy, "dev")
    assert result.returncode == 0, result.stderr
    assert "--secret=custom-secret-dev " in (shims / "gcloud.log").read_text()


def test_a_secret_name_inherited_from_the_shell_is_ignored(shims, tmp_path):
    # The maintainer may have loaded dev and then run prod.
    copy = tree_with_config(tmp_path, "prod", "FEED_TOKEN_SECRET=feed-token-prod\n")
    result = run_copy(shims, copy, "prod", extra_env={"FEED_TOKEN_SECRET": "feed-token-dev"})
    assert result.returncode == 0, result.stderr
    log = (shims / "gcloud.log").read_text()
    assert "--secret=feed-token-prod " in log and "feed-token-dev" not in log


def test_the_repository_config_files_hold_the_secret_names_the_script_reads(shims):
    for env in ("dev", "prod"):
        assert run(shims, env).returncode == 0
    log = (shims / "gcloud.log").read_text()
    assert "--secret=feed-token-dev " in log and "--secret=feed-token-prod " in log


@pytest.mark.parametrize(
    "text",
    ["ENVIRONMENT=dev\n", "FEED_TOKEN_SECRET=Feed_Token\n", 'FEED_TOKEN_SECRET="feed-token-dev\n'],
)
def test_a_missing_or_invalid_secret_name_stops_before_any_gcloud_call(shims, tmp_path, text):
    copy = tree_with_config(tmp_path, "dev", text)
    result = run_copy(shims, copy, "dev")
    assert result.returncode == 2
    assert "FEED_TOKEN_SECRET" in result.stderr and "config/dev.env" in result.stderr
    assert not (shims / "gcloud.log").exists()


def test_a_missing_config_file_is_reported(shims, tmp_path):
    copy = tree_with_config(tmp_path, "prod", "FEED_TOKEN_SECRET=feed-token-prod\n")
    result = run_copy(shims, copy, "dev")
    assert result.returncode == 2 and "config/dev.env" in result.stderr


@pytest.mark.parametrize("env,other", [("dev", "prod"), ("prod", "dev")])
def test_the_file_of_the_chosen_environment_wins_over_the_shell_and_linkcast_env(shims, env, other):
    # The shell holds the other environment (as after `set -a; source config/<other>.env`).
    result = run(
        shims, env,
        extra_env={"FEED_TOKEN_SECRET": f"feed-token-{other}", "LINKCAST_ENV": other},
    )
    assert result.returncode == 0, result.stderr
    log = (shims / "gcloud.log").read_text()
    assert f"--secret=feed-token-{env} " in log and f"feed-token-{other}" not in log
    assert f"linkcast-feed-{env} " in log


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_a_secret_name_missing_from_the_file_is_not_taken_from_the_shell(shims, tmp_path, env):
    copy = tree_with_config(tmp_path, env, "ENVIRONMENT=x\n")
    result = run_copy(shims, copy, env, extra_env={"FEED_TOKEN_SECRET": "feed-token-other"})
    assert result.returncode == 2
    assert "FEED_TOKEN_SECRET" in result.stderr
    assert not (shims / "gcloud.log").exists()


def test_linkcast_env_picks_the_file_and_the_argument_wins(shims):
    assert run(shims, extra_env={"LINKCAST_ENV": "prod"}).returncode == 0
    assert "--secret=feed-token-prod " in (shims / "gcloud.log").read_text()
    assert run(shims, "dev", extra_env={"LINKCAST_ENV": "prod"}).returncode == 0
    assert "--secret=feed-token-dev " in (shims / "gcloud.log").read_text()

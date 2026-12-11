"""Tests of ``scripts/send-link.sh``, run against a local fake server.

The secret is a temporary file in a temporary directory; nothing here touches
the real GCP project or the real ``~/.config/linkcast``.
"""

import json
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "send-link.sh"
SECRET = "s3cr3t-value-for-tests-0123456789"
BRIEF = 'A "quoted" brief\nwith a newline, a \\ backslash and an umlaut: \u00fc'


class FakeEntry:
    """A local HTTP server that records requests and answers one status."""

    def __init__(self):
        self.status = 202
        self.body = {"execution": "exec-123"}
        self.requests = []
        entry = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                entry.requests.append(
                    {
                        "path": self.path,
                        "headers": dict(self.headers),
                        "body": self.rfile.read(length),
                    }
                )
                payload = json.dumps(entry.body).encode()
                self.send_response(entry.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def entry():
    fake = FakeEntry()
    yield fake
    fake.stop()


@pytest.fixture
def secret_file(tmp_path):
    path = tmp_path / "secrets" / "api-secret-dev"
    path.parent.mkdir()
    path.write_text(SECRET + "\n")
    path.chmod(0o600)
    return path


@pytest.fixture
def shim_dir(tmp_path):
    """A PATH directory whose ``curl`` and ``jq`` record their arguments."""
    directory = tmp_path / "shims"
    directory.mkdir()
    for tool in ("curl", "jq"):
        tool_log = tmp_path / f"argv-{tool}.log"
        real = shutil.which(tool)
        assert real, f"{tool} is required"
        shim = directory / tool
        shim.write_text(
            f'#!/bin/bash\nprintf \'%s\\0\' "{tool}" "$@" >> "{tool_log}"\nexec "{real}" "$@"\n'
        )
        shim.chmod(0o755)
    return directory, [tmp_path / "argv-curl.log", tmp_path / "argv-jq.log"]


def run(tmp_path, entry, secret_file, *args, extra_env=None, bash_flags=(), path=None):
    env = {
        "PATH": path or os.environ["PATH"],
        "HOME": str(tmp_path / "home"),
        "LINKCAST_SECRET_FILE": str(secret_file),
        "LINKCAST_ENTRY_URL": entry.url,
    }
    env.update(extra_env or {})
    return subprocess.run(
        ["bash", *bash_flags, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


def test_sends_the_link_with_the_bearer_and_prints_the_execution(
    tmp_path, entry, secret_file
):
    result = run(tmp_path, entry, secret_file, "https://example.com/a", BRIEF)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "202 execution=exec-123"
    (request,) = entry.requests
    assert request["path"] == "/links"
    assert request["headers"]["Authorization"] == f"Bearer {SECRET}"
    assert request["headers"]["Content-Type"] == "application/json"
    assert json.loads(request["body"]) == {
        "url": "https://example.com/a",
        "brief": BRIEF,
    }


def test_the_entry_url_may_end_with_a_slash(tmp_path, entry, secret_file):
    result = run(
        tmp_path,
        entry,
        secret_file,
        "https://example.com/a",
        "b",
        extra_env={"LINKCAST_ENTRY_URL": entry.url + "/"},
    )

    assert result.returncode == 0, result.stderr
    assert entry.requests[0]["path"] == "/links"


@pytest.mark.parametrize(
    ("status", "text"),
    [
        (400, "400"),
        (401, "401"),
        (429, "429"),
        (503, "503"),
        (500, "500"),
        (404, "404"),
    ],
)
def test_error_statuses_give_one_line_and_a_non_zero_exit(
    tmp_path, entry, secret_file, status, text
):
    entry.status = status
    entry.body = {"error": "details the script must not need"}

    result = run(tmp_path, entry, secret_file, "https://example.com/a", BRIEF)

    assert result.returncode != 0
    assert result.stdout == ""
    assert len(result.stderr.strip().splitlines()) == 1
    assert text in result.stderr
    assert len(entry.requests) == 1  # no retry


def test_the_brief_is_never_printed(tmp_path, entry, secret_file):
    for status in (202, 400, 429, 500):
        entry.status = status
        result = run(tmp_path, entry, secret_file, "https://example.com/a", BRIEF)
        assert "quoted" not in result.stdout + result.stderr


def test_default_environment_is_dev_and_files_come_from_the_config_folder(
    tmp_path, entry
):
    config = tmp_path / "home" / ".config" / "linkcast"
    config.mkdir(parents=True)
    (config / "api-secret-dev").write_text(SECRET)
    (config / "api-secret-dev").chmod(0o600)
    (config / "entry-url-dev").write_text(entry.url + "\n")
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home")}

    result = subprocess.run(
        ["bash", str(SCRIPT), "https://example.com/a", "b"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert entry.requests[0]["headers"]["Authorization"] == f"Bearer {SECRET}"


def test_prod_reads_the_prod_files(tmp_path, entry):
    config = tmp_path / "home" / ".config" / "linkcast"
    config.mkdir(parents=True)
    (config / "api-secret-prod").write_text("prod-" + SECRET)
    (config / "api-secret-prod").chmod(0o600)
    (config / "entry-url-prod").write_text(entry.url)
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path / "home"),
        "LINKCAST_ENV": "prod",
    }

    result = subprocess.run(
        ["bash", str(SCRIPT), "https://example.com/a", "b"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert entry.requests[0]["headers"]["Authorization"] == f"Bearer prod-{SECRET}"


@pytest.mark.parametrize("environment", ["staging", "DEV", "", "dev;ls"])
def test_unknown_environment_is_refused_without_a_call(
    tmp_path, entry, secret_file, environment
):
    result = run(
        tmp_path,
        entry,
        secret_file,
        "https://example.com/a",
        "b",
        extra_env={"LINKCAST_ENV": environment},
    )

    assert result.returncode != 0
    assert "LINKCAST_ENV" in result.stderr
    assert entry.requests == []


def test_the_brief_is_optional(tmp_path, entry, secret_file):
    result = run(tmp_path, entry, secret_file, "https://example.com/a")

    assert result.returncode == 0, result.stderr
    (request,) = entry.requests
    assert json.loads(request["body"]) == {"url": "https://example.com/a", "brief": ""}


@pytest.mark.parametrize("args", [(), ("a", "b", "c")])
def test_wrong_number_of_arguments_is_refused(tmp_path, entry, secret_file, args):
    result = run(tmp_path, entry, secret_file, *args)

    assert result.returncode != 0
    assert "usage" in result.stderr.lower()
    assert entry.requests == []


def test_missing_secret_file_is_refused(tmp_path, entry, secret_file):
    secret_file.unlink()

    result = run(tmp_path, entry, secret_file, "https://example.com/a", "b")

    assert result.returncode != 0
    assert "secret" in result.stderr.lower()
    assert entry.requests == []


@pytest.mark.parametrize("content", ["", "\n", "\n\n"])
def test_empty_secret_file_is_refused(tmp_path, entry, secret_file, content):
    secret_file.write_text(content)

    result = run(tmp_path, entry, secret_file, "https://example.com/a", "b")

    assert result.returncode != 0
    assert "empty" in result.stderr.lower()
    assert entry.requests == []


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o400, 0o660, 0o700])
def test_secret_file_with_a_mode_other_than_600_is_refused(
    tmp_path, entry, secret_file, mode
):
    secret_file.chmod(mode)

    result = run(tmp_path, entry, secret_file, "https://example.com/a", "b")

    assert result.returncode != 0
    assert "600" in result.stderr
    assert entry.requests == []


def test_secret_file_inside_a_git_working_tree_is_refused(tmp_path, entry):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    inside = repo / "api-secret-dev"
    inside.write_text(SECRET)
    inside.chmod(0o600)

    result = run(tmp_path, entry, inside, "https://example.com/a", "b")

    assert result.returncode != 0
    assert "git" in result.stderr.lower()
    assert entry.requests == []


def test_missing_entry_url_is_refused(tmp_path, entry, secret_file):
    result = run(
        tmp_path,
        entry,
        secret_file,
        "https://example.com/a",
        "b",
        extra_env={"LINKCAST_ENTRY_URL": ""},
    )

    assert result.returncode != 0
    assert "entry" in result.stderr.lower()
    assert entry.requests == []


def test_unreachable_entry_gives_one_line_and_a_non_zero_exit(
    tmp_path, entry, secret_file
):
    entry.stop()

    result = run(tmp_path, entry, secret_file, "https://example.com/a", "b")

    assert result.returncode != 0
    assert len(result.stderr.strip().splitlines()) == 1
    assert SECRET not in result.stdout + result.stderr


@pytest.mark.parametrize("status", [202, 400, 401, 429, 503, 500])
def test_the_secret_never_shows_in_the_output_or_the_arguments(
    tmp_path, entry, secret_file, shim_dir, status
):
    directory, log = shim_dir  # log: one file per tool, they run in parallel
    entry.status = status
    path = f"{directory}{os.pathsep}{os.environ['PATH']}"

    result = run(
        tmp_path,
        entry,
        secret_file,
        "https://example.com/a",
        BRIEF,
        path=path,
        bash_flags=("-x",),  # the script must switch tracing off itself
    )

    assert SECRET not in result.stdout
    assert SECRET not in result.stderr
    arguments = []
    for path in log:
        arguments += path.read_bytes().decode().split("\0")
    assert "curl" in arguments  # the shim saw the call
    assert not any(SECRET in argument for argument in arguments)
    assert not any("Bearer" in argument for argument in arguments)


def test_the_secret_is_not_in_the_output_of_the_refusals(tmp_path, entry, secret_file):
    secret_file.chmod(0o644)

    result = run(tmp_path, entry, secret_file, "https://example.com/a", "b")

    assert SECRET not in result.stdout + result.stderr


def test_the_script_never_turns_tracing_on():
    text = SCRIPT.read_text()
    assert "set -x" not in text
    assert "set -o xtrace" not in text

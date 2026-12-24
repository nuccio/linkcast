"""Tests of ``scripts/send-digest.sh``, run against a local fake entry.

The script calls ``scripts/send-link.sh`` once per item of a digest file. The
secret is a temporary file; nothing here touches the real GCP project or the
real ``~/.config/linkcast``.
"""

import json
import os
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "send-digest.sh"
SAMPLE = REPO_ROOT / "scripts" / "digests" / "2026-12-07.md"
SECRET = "s3cr3t-value-for-tests-0123456789"


class FakeEntry:
    """A local HTTP server that records requests and answers a list of statuses.

    The n-th request gets the n-th status; requests after the list get 202.
    """

    def __init__(self):
        self.statuses = []
        self.requests = []
        entry = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                entry.requests.append(json.loads(self.rfile.read(length)))
                number = len(entry.requests)
                status = (
                    entry.statuses[number - 1]
                    if number <= len(entry.statuses)
                    else 202
                )
                body = {"execution": f"exec-{number}"} if status == 202 else {}
                payload = json.dumps(body).encode()
                self.send_response(status)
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
def secret_file(tmp_path, entry):
    """The files of dev in a temporary HOME."""
    path = tmp_path / "home" / ".config" / "linkcast" / "api-secret-dev"
    path.parent.mkdir(parents=True)
    path.write_text(SECRET + "\n")
    path.chmod(0o600)
    (path.parent / "entry-url-dev").write_text(entry.url + "\n")
    return path


def run(tmp_path, entry, secret_file, *args, env_args=("--env", "dev"), extra_env=None):
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"), **(extra_env or {})}
    return subprocess.run(
        ["bash", str(SCRIPT), *env_args, *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )


def sample_items():
    """URL and brief of every item of the sample, read independently."""
    pattern = re.compile(
        r"^\d+\. .*?\]\((https?://[^)\s]+)\)\s*\n[ \t]+(\S.*)$", re.MULTILINE
    )
    return [(url, brief.strip()) for url, brief in pattern.findall(SAMPLE.read_text())]


def write_digest(tmp_path, text):
    path = tmp_path / "digest.md"
    path.write_text(text, encoding="utf-8")
    return path


THREE_ITEMS = """# Digest

This digest has 3 items.

1. **[Paper]** [**First**](https://example.com/one)
   Brief one.
2. **[Tips]** [**Second**](https://example.com/two)
   Brief two.
3. **[Tips]** [**Third**](https://example.com/three)
   Brief three.
"""


def test_the_sample_has_nine_items():
    assert len(sample_items()) == 9


def test_sends_every_item_of_the_sample_in_order(tmp_path, entry, secret_file):
    result = run(tmp_path, entry, secret_file, str(SAMPLE))

    assert result.returncode == 0, result.stderr
    assert [(r["url"], r["brief"]) for r in entry.requests] == sample_items()
    assert "exec-9" in result.stdout
    assert "sent 9, failed 0, not sent 0" in result.stdout


def test_never_prints_the_briefs_or_the_secret(tmp_path, entry, secret_file):
    entry.statuses = [202, 503]
    result = run(tmp_path, entry, secret_file, str(SAMPLE))

    output = result.stdout + result.stderr
    assert SECRET not in output
    for _, brief in sample_items():
        assert brief[:40] not in output


def test_dry_run_lists_the_items_and_sends_nothing(tmp_path, entry):
    missing_secret = tmp_path / "no-secret"
    result = run(tmp_path, entry, missing_secret, "--dry-run", str(SAMPLE))

    assert result.returncode == 0, result.stderr
    assert entry.requests == []
    for number, (url, brief) in enumerate(sample_items(), start=1):
        assert f"{number}/9 {url}" in result.stdout
        assert brief[:40] not in result.stdout
    assert "9 links, nothing sent (dry run)" in result.stdout


def test_a_brief_on_several_lines_is_joined_and_kept_verbatim(
    tmp_path, entry, secret_file
):
    digest = write_digest(
        tmp_path,
        '1. **[Paper]** [**A "quoted" title**](https://example.com/a?x=1&y=2)\n'
        "   It's a brief with \"quotes\", a \\ backslash, $HOME and `ticks`,\n"
        "   on two lines.\n"
        "\n"
        "2. [**Plain**](http://example.com/b)\n"
        "   Second brief.\n",
    )
    result = run(tmp_path, entry, secret_file, str(digest))

    assert result.returncode == 0, result.stderr
    assert entry.requests == [
        {
            "url": "https://example.com/a?x=1&y=2",
            "brief": "It's a brief with \"quotes\", a \\ backslash, $HOME and"
            " `ticks`, on two lines.",
        },
        {"url": "http://example.com/b", "brief": "Second brief."},
    ]


def test_continues_after_a_failed_link(tmp_path, entry, secret_file):
    entry.statuses = [202, 503, 400]
    result = run(tmp_path, entry, secret_file, str(write_digest(tmp_path, THREE_ITEMS)))

    assert result.returncode == 1
    assert len(entry.requests) == 3
    assert "503" in result.stdout + result.stderr
    assert "sent 1, failed 2, not sent 0" in result.stdout


@pytest.mark.parametrize("status", [401, 429])
def test_stops_at_once_on_a_wrong_secret_or_the_daily_limit(
    tmp_path, entry, secret_file, status
):
    entry.statuses = [202, status]
    result = run(tmp_path, entry, secret_file, str(write_digest(tmp_path, THREE_ITEMS)))

    assert result.returncode == 1
    assert [r["url"] for r in entry.requests] == [
        "https://example.com/one",
        "https://example.com/two",
    ]
    assert str(status) in result.stdout + result.stderr
    assert "sent 1, failed 1, not sent 1" in result.stdout


def test_stops_when_the_secret_file_is_missing(tmp_path, entry):
    result = run(
        tmp_path, entry, tmp_path / "no-secret", str(write_digest(tmp_path, THREE_ITEMS))
    )

    assert result.returncode == 1
    assert entry.requests == []
    assert "sent 0, failed 1, not sent 2" in result.stdout


def test_a_file_without_items_is_an_error(tmp_path, entry, secret_file):
    digest = write_digest(tmp_path, "# Digest\n\nNothing today.\n")
    result = run(tmp_path, entry, secret_file, str(digest))

    assert result.returncode == 2
    assert entry.requests == []
    assert "no link" in result.stderr


@pytest.mark.parametrize(
    "text",
    [
        "1. **[Paper]** A title without a link\n   A brief.\n",
        "1. [**Title**](https://example.com/a)\n\n2. [**B**](https://example.com/b)\n   Brief.\n",
    ],
    ids=["no-url", "no-brief"],
)
def test_a_malformed_item_stops_before_sending_anything(
    tmp_path, entry, secret_file, text
):
    result = run(tmp_path, entry, secret_file, str(write_digest(tmp_path, text)))

    assert result.returncode == 2
    assert entry.requests == []
    assert "item 1" in result.stderr


def test_a_missing_file_is_an_error(tmp_path, entry, secret_file):
    result = run(tmp_path, entry, secret_file, str(tmp_path / "missing.md"))

    assert result.returncode == 2
    assert "cannot read" in result.stderr


@pytest.mark.parametrize(
    "args",
    [[], ["a.md", "b.md"], ["--force", "a.md"], ["--dry-run"]],
    ids=["none", "two-files", "unknown-option", "dry-run-only"],
)
def test_bad_arguments_print_the_usage(tmp_path, entry, secret_file, args):
    result = run(tmp_path, entry, secret_file, *args)

    assert result.returncode == 2
    assert "usage: send-digest.sh --env dev|prod [--dry-run] <digest.md>" in result.stderr
    assert entry.requests == []


@pytest.mark.parametrize("env_args", [(), ("dev",), ("--env", "staging")])
def test_a_missing_or_unknown_env_and_the_old_form_are_refused(tmp_path, entry, secret_file, env_args):
    result = run(tmp_path, entry, secret_file, str(SAMPLE), env_args=env_args)

    assert result.returncode == 2
    assert "usage: send-digest.sh --env dev|prod" in result.stderr
    assert entry.requests == []


def test_env_is_passed_on_and_the_shell_is_ignored(tmp_path, entry, secret_file):
    directory = secret_file.parent
    (directory / "api-secret-prod").write_text("prod-" + SECRET)
    (directory / "api-secret-prod").chmod(0o600)
    (directory / "entry-url-prod").write_text(entry.url)
    (directory / "entry-url-dev").write_text("http://127.0.0.1:1")
    digest = write_digest(tmp_path, THREE_ITEMS)

    result = run(tmp_path, entry, secret_file, str(digest), env_args=("--env", "prod"),
                 extra_env={"LINKCAST_ENV": "dev", "LINKCAST_ENTRY_URL": "http://127.0.0.1:1"})

    assert result.returncode == 0, result.stdout
    assert len(entry.requests) == 3

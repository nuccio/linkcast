"""Checks on ``website-ctl.sh``.

A copy of the script and of its reader of the project files runs in a temporary
folder, with fake ``firebase``, ``curl`` and ``website-deploy.sh`` and a ``PATH``
that cannot reach the real Firebase CLI. The script of the checkout is never run.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "website-ctl.sh"
PROJECT = "example-project-id"
DISABLE = f"firebase hosting:disable --site linkcast-it --project {PROJECT} --force"
HOSTS = ["linkcast.it", "www.linkcast.it", "linkcast.online", "linkcast.org"]

FIREBASE = """#!/bin/bash
echo "firebase $*" >>"$CALLS"
exit "$DISABLE_RC"
"""
DEPLOY = """#!/bin/bash
echo "website-deploy.sh $*" >>"$CALLS"
exit "$DEPLOY_RC"
"""
# Answers as the site does: the page on the main domain, a redirect on the others.
CURL = """#!/bin/bash
url="${*: -1}"
echo "curl $url" >>"$CALLS"
[[ $url != "https://$DOWN_HOST/" ]] || exit 6
if [[ $url == "https://$ODD_HOST/" ]]; then printf '%s' "$ODD_ANSWER"
elif [[ $FAKE_SITE == off ]]; then printf '404 '
elif [[ $url == "https://linkcast.it/" ]]; then printf '200 '
else printf '301 https://linkcast.it/'
fi
"""


@pytest.fixture
def checkout(tmp_path):
    repo = tmp_path / "repo"
    for folder in ("scripts", "config/prod"):
        (repo / folder).mkdir(parents=True)
    shutil.copy(SCRIPT, repo / "website-ctl.sh")
    shutil.copy(ROOT / "scripts" / "read-env.sh", repo / "scripts")
    (repo / "config" / "prod" / "gcp.env").write_text(f"PROJECT_ID={PROJECT}\n")
    fakes = tmp_path / "bin"
    fakes.mkdir()
    for path, text in (
        (fakes / "firebase", FIREBASE), (fakes / "curl", CURL), (repo / "website-deploy.sh", DEPLOY),
    ):
        path.write_text(text)
        path.chmod(0o755)
    return tmp_path


def run(checkout: Path, *args: str, answer: str = "", **variables: str):
    env = {
        "PATH": f"{checkout / 'bin'}:/usr/bin:/bin",
        "HOME": str(checkout),
        "CALLS": str(checkout / "calls"),
        "FAKE_SITE": "on",
        "DOWN_HOST": "",
        "ODD_HOST": "",
        "ODD_ANSWER": "",
        "DISABLE_RC": "0",
        "DEPLOY_RC": "0",
        **variables,
    }
    return subprocess.run(
        [str(checkout / "repo" / "website-ctl.sh"), *args],
        cwd=checkout, env=env, input=answer, capture_output=True, text=True, timeout=30, check=False,
    )


def calls(checkout: Path) -> list[str]:
    path = checkout / "calls"
    return path.read_text().splitlines() if path.exists() else []


def states(result) -> dict[str, str]:
    """The line of each domain that ``status`` prints; with no terminal, the first follows the question of ``stop``."""
    return dict(re.findall(r"(?:^|confirm: )(\S*linkcast\.\w+): (.+)$", result.stdout, flags=re.MULTILINE))


def test_the_script_is_executable():
    assert SCRIPT.stat().st_mode & 0o111


@pytest.mark.parametrize("args", [[], ["restart"], ["status", "x"], ["stop", "--env", "prod"], [""]])
def test_it_refuses_any_other_argument(checkout, args):
    result = run(checkout, *args)
    assert result.returncode == 1
    assert "usage: ./website-ctl.sh start|stop|status" in result.stderr
    assert not calls(checkout)


def test_the_status_of_a_site_that_is_online(checkout):
    result = run(checkout, "status")
    assert result.returncode == 0, result.stderr
    assert states(result) == {
        host: "online" if host == "linkcast.it" else "redirects to linkcast.it" for host in HOSTS
    }
    assert calls(checkout) == [f"curl https://{host}/" for host in HOSTS]


def test_the_status_of_a_site_that_is_offline(checkout):
    result = run(checkout, "status", FAKE_SITE="off")
    assert result.returncode == 0, result.stderr
    assert states(result) == dict.fromkeys(HOSTS, "offline")


def test_the_status_needs_no_project_file(checkout):
    (checkout / "repo" / "config" / "prod" / "gcp.env").unlink()
    assert run(checkout, "status").returncode == 0


@pytest.mark.parametrize("host", HOSTS)
def test_a_domain_that_does_not_answer_is_an_error_and_the_others_are_shown(checkout, host):
    result = run(checkout, "status", DOWN_HOST=host)
    assert result.returncode == 1
    assert states(result)[host] == "error: no answer"
    assert list(states(result)) == HOSTS


@pytest.mark.parametrize(
    ("host", "answer", "state"),
    [
        ("linkcast.it", "500 ", "error: HTTP 500"),
        ("linkcast.org", "200 ", "error: HTTP 200"),
        ("linkcast.org", "301 https://example.com/", "error: HTTP 301"),
    ],
)
def test_an_unexpected_answer_is_an_error(checkout, host, answer, state):
    result = run(checkout, "status", ODD_HOST=host, ODD_ANSWER=answer)
    assert result.returncode == 1
    assert states(result)[host] == state


def test_stop_disables_the_site_and_shows_the_status(checkout):
    result = run(checkout, "stop", answer="stop\n", FAKE_SITE="off")
    assert result.returncode == 0, result.stderr
    assert calls(checkout) == [DISABLE, *(f"curl https://{host}/" for host in HOSTS)]
    assert states(result) == dict.fromkeys(HOSTS, "offline")


@pytest.mark.parametrize("answer", ["", "\n", "y\n", "STOP\n", "stop it\n"])
def test_stop_without_the_typed_word_changes_nothing(checkout, answer):
    result = run(checkout, "stop", answer=answer)
    assert result.returncode == 1
    assert "nothing changed" in result.stderr
    assert not calls(checkout)


def test_stop_needs_the_project_file(checkout):
    (checkout / "repo" / "config" / "prod" / "gcp.env").unlink()
    result = run(checkout, "stop", answer="stop\n")
    assert result.returncode == 1
    assert "config/prod/gcp.env" in result.stderr
    assert not calls(checkout)


def test_stop_never_uses_the_project_of_the_shell(checkout):
    assert run(checkout, "stop", answer="stop\n", PROJECT_ID="shell-project-id").returncode == 0
    assert calls(checkout)[0] == DISABLE


def test_stop_says_when_the_firebase_cli_is_missing(checkout):
    (checkout / "bin" / "firebase").unlink()
    result = run(checkout, "stop", answer="stop\n")
    assert result.returncode == 1
    assert "brew install firebase-cli" in result.stderr


def test_a_stop_that_fails_says_so(checkout):
    result = run(checkout, "stop", answer="stop\n", DISABLE_RC="1")
    assert result.returncode == 1
    assert "could not stop the site" in result.stderr
    assert calls(checkout) == [DISABLE]


def test_start_publishes_with_the_deploy_script_and_shows_the_status(checkout):
    result = run(checkout, "start")
    assert result.returncode == 0, result.stderr
    assert calls(checkout) == ["website-deploy.sh ", *(f"curl https://{host}/" for host in HOSTS)]
    assert states(result)["linkcast.it"] == "online"


def test_a_start_that_fails_says_so(checkout):
    result = run(checkout, "start", DEPLOY_RC="1")
    assert result.returncode == 1
    assert "website-deploy.sh failed" in result.stderr
    assert calls(checkout) == ["website-deploy.sh "]

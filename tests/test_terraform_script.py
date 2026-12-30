"""Tests of ``terraform.sh`` (#350), with a fake ``terraform`` and a fake ``gcloud``.

A copy of the script and of its reader runs in a repository under ``tmp_path``,
with invented config files and a bare repository on disk as ``origin``. Nothing
here touches GCP, real values or this repository. The environment of the script
is written out below, so the variables that mark a session are only there when a
test adds them.
"""

import os
import pty
import select
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TOKEN = "access-token-for-tests-0123456789"
PROJECTS = {"dev": "test-dev-project", "prod": "test-prod-project"}
USAGE = "usage: ./terraform.sh --env dev|prod foundations|services plan|apply"
QUESTION = b"to apply this plan: "
TIMEOUT = 60

FAKE_GCLOUD = r"""#!/bin/bash
printf '%s\n' "$*" >> "$SHIM_DIR/gcloud.log"
[ "$*" = "auth print-access-token" ] || exit 2
printf '%s\n' "$FAKE_TOKEN"
"""

# It only records what it was given. A plan with -out writes the file it was
# asked for, and apply records whether that file was still there.
FAKE_TERRAFORM = r"""#!/bin/bash
printf '%s\n' "$*" >> "$SHIM_DIR/terraform.log"
printf '%s\n' "${GOOGLE_OAUTH_ACCESS_TOKEN-}" >> "$SHIM_DIR/terraform.token"
env | grep -E '^TF_' | sort > "$SHIM_DIR/terraform.vars"
case "$2" in
  plan)
    for argument in "$@"; do
      case $argument in -out=*) printf 'saved plan\n' > "${argument#-out=}" ;; esac
    done
    exit "${FAKE_PLAN_STATUS-0}"
    ;;
  apply)
    cat "${!#}" > "$SHIM_DIR/applied"
    ;;
esac
"""


def gcp_env(project: str) -> str:
    return f"PROJECT_ID={project}\nREGION=europe-west1\nBUCKET_NAME=test-feed-bucket\nUI_DOMAIN=\n"


class Checkout:
    def __init__(self, folder: Path):
        self.root = folder / "tree"
        self.shims = folder / "shims"
        self.tmp = folder / "tmp"
        for path in (self.root / "scripts", self.shims, self.tmp):
            path.mkdir(parents=True)
        for name, text in (("gcloud", FAKE_GCLOUD), ("terraform", FAKE_TERRAFORM)):
            (self.shims / name).write_text(text)
            (self.shims / name).chmod(0o755)
        self.env = {
            "PATH": f"{self.shims}:/usr/bin:/bin",
            "HOME": str(folder),
            "TMPDIR": str(self.tmp),
            "SHIM_DIR": str(self.shims),
            "FAKE_TOKEN": TOKEN,
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        shutil.copy(REPO_ROOT / "terraform.sh", self.root / "terraform.sh")
        shutil.copy(REPO_ROOT / "scripts" / "read-env.sh", self.root / "scripts" / "read-env.sh")
        (self.root / ".gitignore").write_text("gcp.env\n")
        for env, project in PROJECTS.items():
            self.write_gcp_env(env, gcp_env(project))
        origin = folder / "origin.git"
        self.git("init", "--quiet", "--bare", str(origin), cwd=folder)
        self.git("init", "--quiet", "--initial-branch=main")
        self.git("remote", "add", "origin", str(origin))
        self.commit()
        self.git("push", "--quiet", "origin", "main")

    def write_gcp_env(self, env: str, text: str) -> None:
        (self.root / "config" / env).mkdir(parents=True, exist_ok=True)
        (self.root / "config" / env / "gcp.env").write_text(text)

    def git(self, *arguments: str, cwd: Path | None = None) -> str:
        return subprocess.run(
            ["git", *arguments], cwd=cwd or self.root, env=self.env,
            capture_output=True, text=True, check=True, timeout=TIMEOUT,
        ).stdout.strip()

    def commit(self) -> None:
        self.git("add", "--all")
        self.git("commit", "--quiet", "--allow-empty", "-m", "change")

    def command(self, *arguments: str) -> list[str]:
        return ["/bin/bash", str(self.root / "terraform.sh"), *arguments]

    def run(self, *arguments: str, **extra: str) -> subprocess.CompletedProcess:
        """With no terminal at all."""
        return subprocess.run(
            self.command(*arguments), env={**self.env, **extra}, capture_output=True, text=True,
            stdin=subprocess.DEVNULL, start_new_session=True, timeout=TIMEOUT, check=False,
        )

    def run_in_terminal(self, *arguments: str, answer: str = "", **extra: str) -> tuple[int, str]:
        """In a pseudo-terminal; ``answer`` is typed when the script asks."""
        command, env = self.command(*arguments), {**self.env, **extra}
        pid, terminal = pty.fork()
        if pid == 0:
            os.execve(command[0], command, env)
        output, typed, deadline = b"", False, time.monotonic() + TIMEOUT
        try:
            while True:
                if time.monotonic() > deadline:
                    os.kill(pid, signal.SIGKILL)
                    raise AssertionError(output.decode(errors="replace"))
                if not select.select([terminal], [], [], 1)[0]:
                    continue
                try:
                    chunk = os.read(terminal, 4096)
                except OSError:  # Linux reports the end of the terminal as an error.
                    break
                if not chunk:
                    break
                output += chunk
                if not typed and QUESTION in output:
                    os.write(terminal, f"{answer}\n".encode())
                    typed = True
        finally:
            status = os.waitpid(pid, 0)[1]
            os.close(terminal)
        return os.waitstatus_to_exitcode(status), output.decode(errors="replace")

    def log(self, name: str) -> list[str]:
        path = self.shims / name
        return path.read_text().splitlines() if path.exists() else []

    def calls(self) -> list[str]:
        """The subcommands of terraform that ran."""
        return [line.split()[1] for line in self.log("terraform.log")]


@pytest.fixture
def checkout(tmp_path):
    return Checkout(tmp_path)


def apply(checkout: Checkout, answer: str = "dev", status: str = "2") -> tuple[int, str]:
    return checkout.run_in_terminal(
        "--env", "dev", "services", "apply", answer=answer, FAKE_PLAN_STATUS=status
    )


@pytest.mark.parametrize("name", ["AGENT_ROLE", "CLAUDECODE", "AGENT_GH_LOGIN"])
def test_refuses_a_session(checkout, name):
    for action in ("plan", "apply"):
        code, output = checkout.run_in_terminal("--env", "dev", "services", action, **{name: "1"})

        assert code == 1
        assert "refusing to run inside a Claude Code shell" in output
    assert not checkout.log("terraform.log") and not checkout.log("gcloud.log")


@pytest.mark.parametrize(
    "arguments",
    [
        (),
        ("--env", "dev"),
        ("--env", "dev", "services"),
        ("--env", "staging", "services", "plan"),
        ("--env", "dev", "everything", "plan"),
        ("--env", "dev", "services", "destroy"),
        ("--env", "dev", "services", "plan", "-var=x=y"),
        ("services", "plan", "--env", "dev"),
    ],
)
def test_refuses_any_other_form(checkout, arguments):
    result = checkout.run(*arguments)

    assert result.returncode == 1
    assert USAGE in result.stderr
    assert not checkout.log("terraform.log") and not checkout.log("gcloud.log")


@pytest.mark.parametrize("env", ["dev", "prod"])
@pytest.mark.parametrize("part, folder", [("foundations", "{env}"), ("services", "services-{env}")])
def test_each_environment_and_part_has_its_folder_and_bucket(checkout, env, part, folder):
    result = checkout.run("--env", env, part, "plan")

    assert result.returncode == 0, result.stderr
    chdir = f"-chdir=infra/terraform/{folder.format(env=env)}"
    # A plan never calls apply.
    assert checkout.log("terraform.log") == [
        f"{chdir} init -reconfigure -lockfile=readonly -input=false -backend-config=bucket={PROJECTS[env]}-tfstate",
        f"{chdir} plan -input=false",
    ]
    assert f"Environment: {env}, project: {PROJECTS[env]}" in result.stdout


def test_nothing_of_the_shell_reaches_terraform_and_the_token_is_never_shown(checkout):
    result = checkout.run(
        "--env", "dev", "services", "plan",
        TF_VAR_UI_DOMAIN="shell.example.com", TF_VAR_PROJECT_ID="shell-project",
        TF_CLI_ARGS="-destroy", TF_CLI_ARGS_plan="-destroy", TF_CLI_ARGS_init="-upgrade",
        TF_WORKSPACE="other", TF_DATA_DIR="elsewhere", GOOGLE_OAUTH_ACCESS_TOKEN="token-of-the-shell",
    )

    assert result.returncode == 0, result.stderr
    assert checkout.log("terraform.vars") == [
        "TF_VAR_BUCKET_NAME=test-feed-bucket",
        "TF_VAR_PROJECT_ID=test-dev-project",
        "TF_VAR_REGION=europe-west1",
    ]
    assert checkout.log("terraform.token") == [TOKEN, TOKEN]
    for text in (checkout.log("terraform.log"), checkout.log("gcloud.log")):
        assert TOKEN not in "\n".join(text)
    assert TOKEN not in result.stdout + result.stderr


def test_plan_runs_from_any_commit_and_a_dirty_tree(checkout):
    checkout.commit()
    (checkout.root / "new-file").write_text("x")

    result = checkout.run("--env", "dev", "services", "plan")

    assert result.returncode == 0, result.stderr
    assert checkout.calls() == ["init", "plan"]


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_stops_when_dev_and_prod_name_the_same_project(checkout, env):
    checkout.write_gcp_env("prod", gcp_env(PROJECTS["dev"]))

    result = checkout.run("--env", env, "services", "plan")

    assert result.returncode == 1
    assert "same PROJECT_ID" in result.stderr
    assert not checkout.log("terraform.log") and not checkout.log("gcloud.log")


def test_needs_only_the_file_of_its_environment(checkout):
    (checkout.root / "config" / "prod" / "gcp.env").unlink()

    assert checkout.run("--env", "dev", "services", "plan").returncode == 0
    result = checkout.run("--env", "prod", "services", "plan")
    assert result.returncode == 1
    assert "config/prod/gcp.env not found" in result.stderr


def test_apply_is_refused_with_no_terminal(checkout):
    result = checkout.run("--env", "dev", "services", "apply")

    assert result.returncode == 1
    assert "apply needs a terminal" in result.stderr
    assert not checkout.log("terraform.log")


@pytest.mark.parametrize("file", ["new-file", "scripts/read-env.sh"])
def test_apply_is_refused_on_a_dirty_tree(checkout, file):
    with (checkout.root / file).open("a") as stream:
        stream.write("# changed\n")

    code, output = apply(checkout)

    assert code == 1
    assert "clean working tree" in output
    assert not checkout.log("terraform.log")


def test_apply_is_refused_on_a_commit_outside_main(checkout):
    checkout.commit()

    code, output = apply(checkout)

    assert code == 1
    assert "not in origin/main" in output
    assert not checkout.log("terraform.log")


@pytest.mark.parametrize("answer", ["", "prod", "yes"])
def test_apply_stops_on_anything_but_the_name_of_the_environment(checkout, answer):
    code, output = apply(checkout, answer=answer)

    assert code == 1
    assert "nothing has changed" in output
    assert checkout.calls() == ["init", "plan"]
    assert not list(checkout.tmp.iterdir())


def test_apply_applies_the_plan_that_it_showed_and_removes_it(checkout):
    commit = checkout.git("rev-parse", "--short=12", "HEAD")

    code, output = apply(checkout)

    assert code == 0, output
    assert f"commit {commit}" in output and "WARNING" not in output
    assert TOKEN not in output
    assert checkout.calls() == ["init", "plan", "apply"]
    _, plan, applied = checkout.log("terraform.log")
    saved = plan.split("-out=")[1]
    assert "-detailed-exitcode" in plan
    assert applied == f"-chdir=infra/terraform/services-dev apply -input=false {saved}"
    assert checkout.log("applied") == ["saved plan"]
    assert not Path(saved).exists() and not list(checkout.tmp.iterdir())


def test_apply_from_an_earlier_commit_of_main_warns(checkout):
    checkout.commit()
    checkout.git("push", "--quiet", "origin", "main")
    checkout.git("checkout", "--quiet", "HEAD~1")

    code, output = apply(checkout)

    assert code == 0, output
    assert "WARNING: this is not the latest main" in output


@pytest.mark.parametrize("status, code, text", [("0", 0, "No changes"), ("1", 1, "the plan failed")])
def test_apply_with_nothing_to_apply_or_a_failed_plan_asks_nothing(checkout, status, code, text):
    got, output = apply(checkout, status=status)

    assert got == code
    assert text in output and QUESTION.decode() not in output
    assert checkout.calls() == ["init", "plan"]
    assert not list(checkout.tmp.iterdir())


def test_the_script_is_executable():
    assert os.access(REPO_ROOT / "terraform.sh", os.X_OK)

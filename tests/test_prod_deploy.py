"""The changed functions of the deploy scripts (#288), run with a fake ``gcloud``.

Only functions extracted from the text of a script run, never the script: nothing
reaches Google Cloud. The fake logs its arguments and answers from variables of
the test.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
GCP_DEPLOY = REPO_ROOT / "gcp-deploy.sh"
PIPELINE_DEPLOY = REPO_ROOT / "pipeline-deploy.sh"

FAKE_GCLOUD = r"""#!/bin/bash
printf '%s\n' "$*" >> "$LOG"
case "$*" in
  "secrets versions list"*) [[ ${LIST_FAILS:-} ]] && exit 1; printf '%s' "${VERSIONS:-}" ;;
  "secrets versions access"*) printf 'tok-fake' ;;
  "run services add-iam-policy-binding"*) [[ ${GRANT_FAILS:-} ]] && { echo "NOT_FOUND-fake" >&2; exit 1; } ;;
  "storage cp --no-clobber"*)
    [[ ${COPY_FAILS:-} ]] && exit 1
    target="$BUCKET_DIR/${5##*/}"
    [[ -e $target ]] || cp "$4" "$target" ;;
  *"maxScale"*) echo "${LIVE_MAX:-1}" ;;
  *"containerConcurrency"*) echo 5 ;;
  "run services list"*) [[ ${NO_PAGE:-} ]] || echo "https://example.invalid" ;;
  *"status.url"*) echo "https://example.invalid" ;;
  *"metadata.namespace"*) echo 123456789012 ;;
  "run services describe linkcast-ui-prod"*) echo "Iap Enabled: ${IAP:-false}" ;;
esac
exit 0
"""


def functions(script: Path, *names: str) -> str:
    text = script.read_text(encoding="utf-8")
    found = []
    for name in names:
        match = re.search(rf"^{name}\(\) \{{.*?^\}}$", text, flags=re.MULTILINE | re.DOTALL)
        assert match, name
        found.append(match.group(0))
    return "\n".join(found)


def run(tmp_path: Path, script: Path, names: list[str], variables: str, call: str, **env):
    shims = tmp_path / "shims"
    shims.mkdir(exist_ok=True)
    (shims / "gcloud").write_text(FAKE_GCLOUD)
    (shims / "gcloud").chmod(0o755)
    for folder in ("logs", "bucket"):
        (tmp_path / folder).mkdir(exist_ok=True)
    program = "\n".join(
        [
            "set -euo pipefail",
            "die() { printf 'deploy: %s\\n' \"$*\" >&2; exit 1; }",
            "say() { printf '%s\\n' \"$*\"; }",
            "progress() { :; }",
            "progress_done() { :; }",
            f'LOGDIR="{tmp_path / "logs"}"',
            variables,
            functions(script, *names),
            call,
        ]
    )
    environment = {
        "PATH": f"{shims}:{os.environ['PATH']}",
        "LOG": str(tmp_path / "gcloud.log"),
        "BUCKET_DIR": str(tmp_path / "bucket"),
        **env,
    }
    return subprocess.run(
        ["bash", "-c", program], cwd=REPO_ROOT, env=environment, capture_output=True, text=True, check=False
    )


def calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "gcloud.log"
    return log.read_text().splitlines() if log.exists() else []


# --- gcp-deploy.sh ----------------------------------------------------------

FEED = (
    "AGENTS=0; WITH_TOKEN=0; FEED_TOKEN=; ENVIRONMENT=prod; SERVICE=linkcast-feed-prod; REGION=r; "
    "PROJECT_ID=p; BUCKET_NAME=b; FEED_SA=sa; FEED_TITLE='LinkCast Pro'; IMAGE_REPO=repo; COMMIT=c; "
    "FEED_TOKEN_SECRET=feed-token-prod; STEP="
)


@pytest.mark.parametrize("agents", [0, 1])
def test_the_feed_is_public_only_in_the_maintainers_mode(agents, tmp_path):
    result = run(tmp_path, GCP_DEPLOY, ["step_deploy"], f"{FEED}; AGENTS={agents}", "step_deploy")
    assert result.returncode == 0, result.stderr
    deploy = next(line for line in calls(tmp_path) if line.startswith("run deploy "))
    assert ("--allow-unauthenticated" in deploy) == (not agents)
    assert "FEED_TITLE=LinkCast Pro " in deploy


def test_a_secret_with_no_version_skips_the_checks_with_the_token(tmp_path):
    result = run(tmp_path, GCP_DEPLOY, ["read_feed_token"], FEED, 'read_feed_token; echo "with=$WITH_TOKEN"')
    assert result.returncode == 0, result.stderr
    assert "no enabled version" in result.stdout and "with=0" in result.stdout
    assert not any("versions access" in line for line in calls(tmp_path))


def test_a_secret_with_a_version_is_read_and_never_printed(tmp_path):
    result = run(
        tmp_path, GCP_DEPLOY, ["read_feed_token"], FEED, 'read_feed_token; echo "with=$WITH_TOKEN"', VERSIONS="1"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "with=1\n"
    assert "--filter=state=ENABLED" in calls(tmp_path)[0]


def test_a_read_error_is_not_no_version(tmp_path):
    result = run(tmp_path, GCP_DEPLOY, ["read_feed_token"], FEED, "read_feed_token; echo after", LIST_FAILS="1")
    assert result.returncode == 1
    assert "could not read the versions" in result.stderr and "after" not in result.stdout


def test_the_cover_and_the_test_episode_are_uploaded_only_if_missing(tmp_path):
    (tmp_path / "bucket").mkdir()
    (tmp_path / "bucket" / "linkcast-cover-v1.png").write_bytes(b"mine")
    result = run(tmp_path, GCP_DEPLOY, ["step_files"], FEED, "step_files")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "bucket" / "linkcast-cover-v1.png").read_bytes() == b"mine"
    episode = (tmp_path / "bucket" / "test-episode.mp3").read_bytes()
    assert episode == (REPO_ROOT / "infra" / "test-episode.mp3").read_bytes()
    assert all("gs://b/prod/" in line and "--project p" in line for line in calls(tmp_path))


def test_the_files_are_not_uploaded_in_agents_mode(tmp_path):
    result = run(tmp_path, GCP_DEPLOY, ["step_files"], f"{FEED}; AGENTS=1", "step_files")
    assert result.returncode == 0 and calls(tmp_path) == []


def test_a_failed_upload_stops(tmp_path):
    result = run(tmp_path, GCP_DEPLOY, ["step_files"], FEED, "step_files", COPY_FAILS="1")
    assert result.returncode == 1 and "could not upload" in result.stderr


# --- pipeline-deploy.sh ------------------------------------------------------


def pipeline(env: str, agents: int = 0) -> str:
    return (
        f"AGENTS={agents}; ENVIRONMENT={env}; PROJECT_ID=p; REGION=r; COMMIT=c; IMAGE_REPO=repo; SRC=/nowhere; "
        "PIPELINE_BUCKET=pb; FEED_BUCKET=fb; MOCK_STEPS=; TTS_VOICE=v; REWRITE_MODEL=m; STEP_MAX_INSTANCES=1; "
        "STEP_CONCURRENCY=5; DAILY_EPISODE_LIMIT=10; DIGEST_MAX_ITEMS=5; PROJECT_NUMBER=123456789012; "
        "STEP_SA=step; WORKFLOW_SA=wf; ENTRY_SA=entry; UI_SA=ui; UI_API_SA=api; AGENT_SA=agent; "
        "STEP=; INVOKER_ARGS=(); SEL_STEPS='extraction feed'; DEPLOY_WORKFLOW=0; DEPLOY_ENTRY=0; "
        "DEPLOY_UI_API=1; DEPLOY_UI=1; STEPS='extraction rewrite audio mp3 feed'; "
        "UI_DOMAIN=${T_UI:-}; FEED_DOMAIN=${T_FEED:-}; ENTRY_DOMAIN=${T_ENTRY:-}"
    )


DEPLOY = [
    "step_deploy", "grant_invoker", "check_live_maxima", "service_url", "public_url", "iap_audience",
    "deploy_ui_service",
]


def deploy(tmp_path: Path, env: str, agents: int = 0, **extra):
    # check_closed calls the service with curl: it is replaced, the rest is the script's.
    return run(
        tmp_path, PIPELINE_DEPLOY, DEPLOY, pipeline(env, agents) + "; check_closed() { :; }", "step_deploy", **extra
    )


def grants(tmp_path: Path) -> list[str]:
    return [line for line in calls(tmp_path) if "add-iam-policy-binding" in line]


@pytest.mark.parametrize("iap", ["false", "true"])
def test_prod_grants_only_the_invokers_of_its_services(iap, tmp_path):
    result = deploy(tmp_path, "prod", IAP=iap)
    assert result.returncode == 0, result.stderr
    granted = [
        (line.split()[3], re.search(r"--member=serviceAccount:(\S+?)@", line).group(1)) for line in grants(tmp_path)
    ]
    expected = [
        ("linkcast-step-extraction-prod", "wf"),
        ("linkcast-step-feed-prod", "wf"),
        ("linkcast-ui-api-prod", "ui"),
    ]
    if iap == "true":
        expected.append(("linkcast-ui-prod", "service-123456789012"))
    assert granted == expected
    assert all("--role=roles/run.invoker" in line and "--project p" in line for line in grants(tmp_path))
    # The project number and the addresses are never printed.
    assert "123456789012" not in result.stdout and "gserviceaccount" not in result.stdout
    assert ("IAP is on" in result.stdout) == (iap == "true")


def test_a_second_run_makes_the_same_grants(tmp_path):
    assert deploy(tmp_path, "prod", IAP="true").returncode == 0
    first = grants(tmp_path)
    (tmp_path / "gcloud.log").unlink()
    assert deploy(tmp_path, "prod", IAP="true").returncode == 0
    assert grants(tmp_path) == first


def test_the_backend_gets_the_address_of_the_page_after_the_page_exists(tmp_path):
    assert deploy(tmp_path, "prod").returncode == 0
    log = calls(tmp_path)
    update = next(i for i, line in enumerate(log) if line.startswith("run services update linkcast-ui-api-prod"))
    assert "--update-env-vars=PAGE_URL=https://example.invalid" in log[update]
    assert update > next(i for i, line in enumerate(log) if line.startswith("run deploy linkcast-ui-prod"))


def variables_of(tmp_path: Path, service: str) -> dict[str, str]:
    """The variables that the deploy of ``service`` sets."""
    line = next(line for line in calls(tmp_path) if line.startswith(f"run deploy {service} "))
    pairs = re.search(r"--set-env-vars=\^@\^(\S+)", line).group(1).split("@")
    return dict(pair.split("=", 1) for pair in pairs)


CLOUD_RUN = "https://example.invalid"
DOMAINS = {"T_UI": "page.example.com", "T_FEED": "feed.example.com", "T_ENTRY": "entry.example.com"}


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_users_see_the_domains_and_internal_calls_keep_the_cloud_run_address(env, tmp_path):
    result = deploy(tmp_path, env, **DOMAINS)
    assert result.returncode == 0, result.stderr
    page, backend = variables_of(tmp_path, f"linkcast-ui-{env}"), variables_of(tmp_path, f"linkcast-ui-api-{env}")
    assert (page["FEED_URL"], page["ENTRY_URL"]) == ("https://feed.example.com", "https://entry.example.com")
    assert backend["PAGE_URL"] == "https://page.example.com"
    assert page["API_URL"] == backend["ENTRY_URL"] == CLOUD_RUN
    updates = [line for line in calls(tmp_path) if "--update-env-vars" in line]
    assert all("--update-env-vars=PAGE_URL=https://page.example.com" in line for line in updates)
    assert len(updates) == (env == "prod")


@pytest.mark.parametrize("env", ["dev", "prod"])
@pytest.mark.parametrize("missing", DOMAINS)
def test_a_service_without_a_domain_keeps_its_cloud_run_address(missing, env, tmp_path):
    result = deploy(tmp_path, env, **{name: value for name, value in DOMAINS.items() if name != missing})
    assert result.returncode == 0, result.stderr
    page, backend = variables_of(tmp_path, f"linkcast-ui-{env}"), variables_of(tmp_path, f"linkcast-ui-api-{env}")
    shown = {"T_UI": backend["PAGE_URL"], "T_FEED": page["FEED_URL"], "T_ENTRY": page["ENTRY_URL"]}
    assert shown == {name: CLOUD_RUN if name == missing else f"https://{DOMAINS[name]}" for name in DOMAINS}


def test_the_backend_has_no_address_of_a_page_that_does_not_exist_yet(tmp_path):
    result = deploy(tmp_path, "dev", NO_PAGE="1", **DOMAINS)
    assert result.returncode == 0, result.stderr
    assert variables_of(tmp_path, "linkcast-ui-api-dev")["PAGE_URL"] == ""


@pytest.mark.parametrize("env,agents", [("dev", 0), ("dev", 1)])
def test_dev_gets_no_grant_and_no_update(env, agents, tmp_path):
    result = deploy(tmp_path, env, agents, IAP="true")
    assert result.returncode == 0, result.stderr
    assert grants(tmp_path) == []
    assert not any(line.startswith("run services update") for line in calls(tmp_path))


def test_a_grant_that_fails_stops_and_says_to_run_again(tmp_path):
    result = deploy(tmp_path, "prod", GRANT_FAILS="1")
    assert result.returncode == 1
    assert "run the same command again" in result.stderr
    log = tmp_path / "logs" / "grant-linkcast-step-extraction-prod.log"
    assert log.read_text() == "NOT_FOUND-fake\n"
    assert str(log) in result.stderr and "NOT_FOUND-fake" not in result.stdout + result.stderr

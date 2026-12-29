"""Checks on where the names of the secrets and of the service accounts live (#179).

``config/<env>/app.env`` defines them, ``config/<env>/gcp.example.env`` is the
template of the maintainer's local ``gcp.env``, and the scripts and runbooks use
the variables. The functions of the deploy scripts that read these files are
extracted from the script text and run in bash against temporary files, with the
shared reader ``scripts/read-env.sh``: the scripts themselves are never run.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
GCP_DEPLOY = REPO_ROOT / "gcp-deploy.sh"
PIPELINE_DEPLOY = REPO_ROOT / "pipeline-deploy.sh"
FEED_URL = REPO_ROOT / "scripts" / "feed-url.sh"
READER = REPO_ROOT / "scripts" / "read-env.sh"
EXAMPLE = REPO_ROOT / "config" / "dev" / "gcp.example.env"
# The template of the local file of prod, which has a project of its own (#276).
PROD_EXAMPLE = REPO_ROOT / "config" / "prod" / "gcp.example.env"
ENVIRONMENTS = ("dev", "prod")

# The variable, and the name it has today in each environment.
NAMES = {
    "FEED_TOKEN_SECRET": "feed-token-{env}",
    "API_SECRET_NAME": "linkcast-api-secret-{env}",
    "FEED_SA": "linkcast-feed-{env}",
    "STEP_SA": "linkcast-step-{env}",
    "WORKFLOW_SA": "linkcast-workflow-{env}",
    "ENTRY_SA": "linkcast-entry-{env}",
    "UI_SA": "linkcast-ui-{env}",
    "UI_API_SA": "linkcast-ui-api-{env}",
}
# The account of the worker sessions (#233): only in config/dev/app.env.
AGENT_NAME = "AGENT_SA"
# The custom domains of the services (#298), optional: empty in the templates.
DOMAIN_VARIABLES = ["UI_DOMAIN", "FEED_DOMAIN", "ENTRY_DOMAIN"]
GCP_VARIABLES = [
    "PROJECT_ID",
    "REGION",
    "BUCKET_NAME",
    "PIPELINE_BUCKET",
    "BILLING_ACCOUNT",
    "AGENT_GOOGLE_ACCOUNT",
    "TEST_USER",
    *DOMAIN_VARIABLES,
]
# The website (#291, #309): only in prod.
WEBSITE_VARIABLES = ["WEBSITE_SITE_ID", "WEBSITE_DOMAIN", "WEBSITE_REDIRECT_DOMAINS"]
PROD_GCP_VARIABLES = [
    "PROJECT_ID", "REGION", "BUCKET_NAME", "PIPELINE_BUCKET", "BILLING_ACCOUNT", *WEBSITE_VARIABLES,
    *DOMAIN_VARIABLES,
]
VALID_GCP_ENV = (
    'PROJECT_ID=my-project-1\nREGION=europe-west1\nBUCKET_NAME=my-feed-bucket\n'
    'PIPELINE_BUCKET=my-pipeline-bucket\n'
)
# The values of the removed digest reader (#252), odd on purpose: an old gcp.env may hold them.
OLD_GCP_LINES = 'DIGEST_PARENT_PAGE_ID="not a page id"\nDIGEST_TITLE_PREFIX=@\n'


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def unquote(raw: str) -> str:
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    return raw


def env_values(path: Path) -> dict[str, str]:
    """The NAME=value lines of a file, with one pair of quotes removed."""
    return {
        name: unquote(raw)
        for name, raw in re.findall(r"^([A-Z][A-Z0-9_]*)=(.*)$", read(path), flags=re.MULTILINE)
    }


def config(env: str) -> dict[str, str]:
    return env_values(REPO_ROOT / "config" / env / "app.env")


# ---------------------------------------------------------------- the files


def test_both_config_files_define_every_name_with_the_same_set_of_variables():
    # Only dev has the account of the worker sessions: sessions get no access to prod.
    assert set(config("dev")) - {AGENT_NAME} == set(config("prod"))
    assert config("dev")[AGENT_NAME] == "linkcast-agent-dev"
    assert AGENT_NAME not in config("prod")
    for env in ENVIRONMENTS:
        values = config(env)
        for name, pattern in NAMES.items():
            # What is deployed does not change: the names in use today.
            assert values[name] == pattern.format(env=env), (env, name)


def test_names_have_no_environment_suffix_and_no_project_id():
    for env in ENVIRONMENTS:
        for name in config(env):
            assert not name.endswith(("_DEV", "_PROD"))
        for name in NAMES:
            assert "@" not in config(env)[name]
            assert re.fullmatch(r"[a-z][a-z0-9-]+[a-z0-9]", config(env)[name])


def assert_quoted_variables(path: Path, names: list[str]) -> None:
    # Terraform reads the file too (-var-file), so every value is a quoted string.
    lines = [line for line in read(path).splitlines() if line and not line.startswith("#")]
    assert [line.split("=", 1)[0] for line in lines] == names
    for line in lines:
        assert re.fullmatch(r'[A-Z_]+="[^"$`\\]*"', line), line


def test_gcp_example_has_exactly_its_variables_with_placeholders():
    body = read(EXAMPLE)
    assert_quoted_variables(EXAMPLE, GCP_VARIABLES)
    values = env_values(EXAMPLE)
    for name in ("PROJECT_ID", "BUCKET_NAME", "PIPELINE_BUCKET", "BILLING_ACCOUNT", "AGENT_GOOGLE_ACCOUNT", "TEST_USER"):
        assert values[name] == f"<{name}>"
    assert values["REGION"] == "europe-west1"
    assert not re.search(r"^\s*export\b", body, flags=re.MULTILINE)
    assert "Copy this file to config/dev/gcp.env" in body
    code = re.sub(r"#.*", "", body)
    assert "FEED_TOKEN" not in code and "SERVICE_URL" not in code


def test_the_template_of_prod_has_exactly_its_variables_in_double_quotes():
    assert_quoted_variables(PROD_EXAMPLE, PROD_GCP_VARIABLES)
    values = env_values(PROD_EXAMPLE)
    for name in ("PROJECT_ID", "BUCKET_NAME", "PIPELINE_BUCKET", "BILLING_ACCOUNT", *WEBSITE_VARIABLES):
        assert values[name] == f"<{name}>"
    assert values["REGION"] == "europe-west1"


FILES_IN_THE_FORMAT = [
    *(REPO_ROOT / "config" / env / "app.env" for env in ENVIRONMENTS),
    EXAMPLE,
    PROD_EXAMPLE,
]


@pytest.mark.parametrize("path", FILES_IN_THE_FORMAT, ids=lambda p: f"{p.parent.name}-{p.name}")
def test_files_are_plain_name_value_lists(path):
    for number, line in enumerate(read(path).splitlines(), start=1):
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([A-Z][A-Z0-9_]*)=(.*)", line)
        assert match, f"{path.name}:{number} is not NAME=value"
        raw = match.group(2)
        quoted = re.fullmatch(r'"[^"$`\\]*"', raw)
        bare = re.fullmatch(r"[A-Za-z0-9._,/:@+%=-]*", raw)
        assert quoted or bare, f"{path.name}:{number}: a value needs quotes"
        if re.search(r"[ <>]", raw):
            assert quoted, f"{path.name}:{number}: a value with spaces or <> is quoted"


def test_the_title_with_spaces_is_quoted():
    assert 'FEED_TITLE="LinkCast (dev)"' in read(REPO_ROOT / "config" / "dev" / "app.env").splitlines()
    assert config("dev")["FEED_TITLE"] == "LinkCast (dev)"
    assert 'FEED_TITLE="LinkCast Pro"' in read(REPO_ROOT / "config" / "prod" / "app.env").splitlines()
    assert config("prod")["FEED_TITLE"] == "LinkCast Pro"


def test_gitignore_and_dockerignore_keep_gcp_env_out():
    assert "**/gcp.env" in read(REPO_ROOT / ".dockerignore").splitlines()
    assert "setup.sh" in read(REPO_ROOT / ".dockerignore").splitlines()
    assert not (REPO_ROOT / "infra" / "env.example.sh").exists()


# ----------------------------------------------- names written out in full


def text_files() -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    )
    found = []
    for name in result.stdout.splitlines():
        path = REPO_ROOT / name
        if path.is_file() and path.suffix not in {".png", ".mp3", ".lock", ".jpg", ".woff2"}:
            found.append(path)
    return found


# Not scanned for names written in full: the files that define the names, the
# tests (they check the values), and one diagram of #1 drawn with its names.
FULL_NAME_EXCEPTIONS = {
    "config/dev/app.env", "config/prod/app.env",  # they define the names
    "docs/diagrams/issue-1-architecture.svg",  # a drawing of the first setup, with its secret
    ".env.example",  # the deny entry Read(**/.env.*) matches it, so no session can edit it
}
FULL_NAME_PATTERNS = {
    "feed token secret": r"\bfeed-token-(?:dev|prod|<env>|\$\{?ENVIRONMENT\}?)",
    "API secret": r"\blinkcast-api-secret-",
    "Notion token secret": r"\blinkcast-notion-token-",
    "service account address": (
        r"linkcast-(?:feed|step|workflow|entry|digest|ui|ui-api)-"
        r"(?:dev|prod|<env>|\$\{?ENVIRONMENT\}?)@"
    ),
}


def test_no_script_or_document_writes_a_secret_or_an_account_name_in_full():
    problems = []
    for path in text_files():
        relative = path.relative_to(REPO_ROOT).as_posix()
        if relative.startswith("tests/") or relative in FULL_NAME_EXCEPTIONS:
            continue
        body = read(path)
        for label, pattern in FULL_NAME_PATTERNS.items():
            if re.search(pattern, body):
                problems.append(f"{relative}: {label}")
    assert problems == []


def test_the_full_name_check_catches_the_old_forms():
    sample = (
        '--set-secrets="API_SECRET=linkcast-api-secret-${ENVIRONMENT}:latest"\n'
        "gcloud secrets create feed-token-dev\n"
        "linkcast-notion-token-prod\n"
        "linkcast-entry-dev@${PROJECT_ID}.iam.gserviceaccount.com\n"
    )
    for pattern in FULL_NAME_PATTERNS.values():
        assert re.search(pattern, sample)
    fine = "${ENTRY_SA}@${PROJECT_ID}.iam.gserviceaccount.com\nlinkcast-entry-dev: open\n"
    for pattern in FULL_NAME_PATTERNS.values():
        assert not re.search(pattern, fine)


# The files that may still name setup.sh: the entries that ignore or deny it,
# and the agents' rules, which keep covering an old local copy.
OLD_NAME_EXCEPTIONS = {
    ".gitignore", ".dockerignore", ".claude/settings.json",
    "CLAUDE.md", "SECURITY.md", "docs/maintainer-agent-workflow.md",
}
MIGRATION_HEADING = "## Moving from setup.sh to gcp.env\n"


def without_migration_note(relative: str, body: str) -> str:
    """infra/setup.md may name setup.sh in its migration note only."""
    if relative != "infra/setup.md":
        return body
    start = body.index(MIGRATION_HEADING)
    end = body.index("\n## ", start + 1)
    return body[:start] + body[end:]


def test_setup_sh_and_env_example_sh_are_not_mentioned_any_more():
    problems = []
    for path in text_files():
        relative = path.relative_to(REPO_ROOT).as_posix()
        if relative.startswith("tests/") or relative in OLD_NAME_EXCEPTIONS:
            continue
        body = without_migration_note(relative, read(path))
        for old in (r"setup\.sh\b", r"env\.example\.sh"):
            if re.search(old, body):
                problems.append(f"{relative}: {old}")
    assert problems == []


def test_the_migration_note_says_the_order_and_what_goes():
    body = read(REPO_ROOT / "infra" / "setup.md")
    start = body.index(MIGRATION_HEADING)
    note = body[start : body.index("\n## ", start + 1)]
    assert note.index("git pull --ff-only") < note.index("cp config/dev/gcp.example.env config/dev/gcp.env")
    assert "not be clean" in note
    for needle in ("`export`", "`SA`", "`IMAGE`", "`NOTION_TOKEN_VALUE`", "rm setup.sh"):
        assert needle in note, needle
    # The migration note lists the variables of the old setup.sh.
    for name in GCP_VARIABLES:
        # None of these was in the old setup.sh.
        if name not in ("BILLING_ACCOUNT", "AGENT_GOOGLE_ACCOUNT", "TEST_USER", *DOMAIN_VARIABLES):
            assert f"`{name}`" in note


def test_the_loading_line_is_the_same_everywhere():
    line = "set -a; source config/dev/gcp.env; source config/dev/app.env; set +a"
    prod = "set -a; source config/prod/gcp.env; source config/prod/app.env; set +a"
    setup = read(REPO_ROOT / "infra" / "setup.md")
    assert setup.count(line) >= 3
    assert prod in setup
    assert read(REPO_ROOT / "infra" / "terraform.md").count(prod) >= 2
    for path in [*(REPO_ROOT / "infra").glob("*.md"), *(REPO_ROOT / "docs").glob("*.md"), REPO_ROOT / "CLAUDE.md"]:
        assert "config/dev/gcp.env; source config/prod/app.env" not in read(path), path.name
    assert "run the line again every time you change environment" in setup.lower()
    for name in ("pipeline", "digest-sender", "ctl"):
        assert line in read(REPO_ROOT / "infra" / f"{name}.md"), name
    for path in (REPO_ROOT / "infra").glob("*.md"):
        for block in re.findall(r"```bash\n(.*?)```", read(path), flags=re.DOTALL):
            for found in re.findall(r"^\s*set -a;.*$", block, flags=re.MULTILINE):
                assert found.strip() in {line, prod}, (path.name, found)


# -------------------------------------------- every variable is defined

DEFINED = set(config("dev")) | set(env_values(EXAMPLE))
# Shell and read-in values that no file defines.
READ_IN = {"HOME", "FEED_TOKEN", "SERVICE_URL", "PATH", "EXECUTION", "ENTRY_URL"}


def assigned_in(body: str) -> set[str]:
    names = set(re.findall(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=", body, flags=re.MULTILINE))
    names |= set(re.findall(r"\bread -rs?\s+([A-Za-z_]\w*)", body))
    names |= set(re.findall(r"\bfor ([A-Za-z_]\w*) in\b", body))
    names |= set(re.findall(r"[;&|(]\s*([A-Za-z_]\w*)=", body))
    return names


@pytest.mark.parametrize(
    "name", ["setup", "pipeline", "digest-sender", "digest-connector", "ctl", "agents-access", "ui", "terraform", "terraform-dev"]
)
def test_every_variable_a_runbook_uses_is_defined(name):
    body = read(REPO_ROOT / "infra" / f"{name}.md")
    blocks = re.findall(r"```bash\n(.*?)```", body, flags=re.DOTALL)
    allowed = DEFINED | assigned_in("\n".join(blocks)) | READ_IN
    if name == "terraform":
        allowed |= set(env_values(PROD_EXAMPLE))
    for block in blocks:
        used = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", block))
        assert used <= allowed, (name, used - allowed)


def test_a_runbook_variable_that_nothing_defines_would_be_caught():
    block = 'gcloud secrets create "$FORGOTTEN_SECRET"\n'
    used = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", block))
    assert used - (DEFINED | assigned_in(block) | READ_IN) == {"FORGOTTEN_SECRET"}


NAME_VARIABLE = r"\b([A-Z][A-Z0-9_]*(?:_SA|_SECRET_NAME|_TOKEN_SECRET))\b"


def test_the_reader_knows_every_name_of_the_files():
    reader = read(READER)
    for variable, names in (("APP_ENV_NAMES", set(config("dev"))), ("GCP_ENV_NAMES", set(GCP_VARIABLES + PROD_GCP_VARIABLES))):
        listed = re.search(rf'^{variable}="([^"]*)"', reader, flags=re.MULTILINE).group(1).split()
        assert set(listed) == names, variable


def test_every_name_variable_a_script_uses_is_defined():
    for script in (GCP_DEPLOY, PIPELINE_DEPLOY, FEED_URL):
        used = set(re.findall(NAME_VARIABLE, read(script)))
        assert used <= set(config("dev")), (script.name, used - set(config("dev")))
    # The names the scripts read are all in the config files, and the other way round.
    pipeline = set(re.findall(NAME_VARIABLE, read(PIPELINE_DEPLOY)))
    assert pipeline == set(NAMES) | {AGENT_NAME}


def test_the_new_names_are_never_passed_to_a_service_as_an_environment_variable():
    for script in (GCP_DEPLOY, PIPELINE_DEPLOY):
        for line in read(script).splitlines():
            if "env-vars" in line:
                # The one exception (#262): the entry gets the address of the backend's account.
                line = line.replace("BACKEND_ACCOUNT=${UI_API_SA}@", "")
                for name in NAMES:
                    assert name not in line, (script.name, name)


def test_scripts_use_the_variables_and_the_config_holds_the_old_names():
    pipeline = read(PIPELINE_DEPLOY)
    assert '--service-account="${STEP_SA}@${PROJECT_ID}.iam.gserviceaccount.com"' in pipeline
    assert '--service-account="${WORKFLOW_SA}@${PROJECT_ID}.iam.gserviceaccount.com"' in pipeline
    assert '--service-account="${ENTRY_SA}@${PROJECT_ID}.iam.gserviceaccount.com"' in pipeline
    assert "--set-secrets" not in pipeline  # no service of the pipeline receives a secret (#262)
    assert '"projects/${PROJECT_ID}/serviceAccounts/${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com"' in pipeline
    gcp = read(GCP_DEPLOY)
    assert '--service-account="${FEED_SA}@${PROJECT_ID}.iam.gserviceaccount.com"' in gcp
    assert "--clear-secrets" in gcp
    assert '--secret="$FEED_TOKEN_SECRET"' in gcp
    assert "IMAGE=" not in gcp and "SA=" not in gcp.replace("FEED_SA=", "").replace("AGENT_SA=", "")
    assert 'IMAGE_REPO="${REGION}-docker.pkg.dev/${PROJECT_ID}/linkcast/linkcast"' in gcp
    for env in ENVIRONMENTS:
        values = config(env)
        assert values["API_SECRET_NAME"] == f"linkcast-api-secret-{env}"
        assert values["FEED_SA"] == f"linkcast-feed-{env}"


# ------------------------------------------------ the parsing functions


def function_text(script: Path, name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", read(script), flags=re.DOTALL | re.MULTILINE)
    assert match, f"{script.name} has no function {name}"
    return match.group(0)


def run_bash(script: Path, functions: list[str], call: str, cwd: Path, show: list[str],
             extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    """Run functions of a deploy script, with its variable initialisations and the reader, in bash."""
    text = read(script)
    head = text.split("\nsay() ")[0]
    init = "\n".join(re.findall(r'^[A-Z_]+=(?:"[^"]*"|\d+)$', head, flags=re.MULTILINE))
    (cwd / "scripts").mkdir(exist_ok=True)
    (cwd / "scripts" / "read-env.sh").write_text(read(READER), encoding="utf-8")
    program = "\n".join(
        [
            "set -euo pipefail",
            "die() { printf 'deploy: %s\\n' \"$*\" >&2; exit 1; }",
            init,
            "source scripts/read-env.sh",
            *(function_text(script, name) for name in functions),
            call,
            *(f'printf "%s=%s\\n" {name} "${{{name}:-}}"' for name in show),
        ]
    )
    env = {"PATH": os.environ["PATH"], **(extra_env or {})}
    return subprocess.run(
        ["bash", "-c", program], cwd=cwd, env=env, capture_output=True, text=True, check=False
    )


def output_values(result: subprocess.CompletedProcess) -> dict[str, str]:
    return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)


def test_there_is_one_reader_and_no_copy_of_the_parser():
    assert "parse_assignment() {" in read(READER)
    for script in (GCP_DEPLOY, PIPELINE_DEPLOY, FEED_URL, REPO_ROOT / "linkcast-ctl.sh"):
        assert "parse_assignment" not in read(script), script.name
        assert "read-env.sh" in read(script), script.name


PARSE_CASES = [
    ("NAME=value", "NAME", "value", True),
    ("NAME=", "NAME", "", True),
    ('NAME="two words"', "NAME", "two words", True),
    ("NAME='two words'", "NAME", "two words", True),
    ('FEED_TITLE="LinkCast (dev)"', "FEED_TITLE", "LinkCast (dev)", True),
    ('PROJECT_ID="<PROJECT_ID>"', "PROJECT_ID", "<PROJECT_ID>", True),
    ("MODEL=gemini-3.5-flash-lite", "MODEL", "gemini-3.5-flash-lite", True),
    ("FEED_TITLE=LinkCast (dev)", None, None, False),  # spaces need quotes
    ('NAME="unbalanced', None, None, False),
    ("NAME=unbalanced\"", None, None, False),
    ("NAME='mixed\"", None, None, False),
    ('FEED_TITLE="L\'uomo e l\'IA"', "FEED_TITLE", "L'uomo e l'IA", True),
    ("NAME='it\\'s'", None, None, False),
    ('NAME="', None, None, False),
    ('NAME="a"b"', None, None, False),
    ('NAME="a$b"', None, None, False),
    ('NAME="a`b"', None, None, False),
    ('NAME="a\\b"', None, None, False),
    ("export NAME=value", None, None, False),
    ("NAME = value", None, None, False),
    ("name=value", None, None, False),
    ("NAME=a;b", None, None, False),
    ("NAME=<a>", None, None, False),
    ("# a comment", None, None, False),
]


@pytest.mark.parametrize("line,name,value,ok", PARSE_CASES)
def test_parse_assignment(line, name, value, ok, tmp_path):
    program = (
        function_text(READER, "parse_assignment")
        + 'if parse_assignment "$LINE"; then printf "ok\\n%s\\n%s\\n" "$P_NAME" "$P_VALUE"; else printf "no\\n"; fi\n'
    )
    result = subprocess.run(
        ["bash", "-c", program], env={"PATH": os.environ["PATH"], "LINE": line},
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.split("\n")
    if ok:
        assert lines[:3] == ["ok", name, value]
    else:
        assert lines[0] == "no"


# ------------------------------------- pipeline-deploy.sh reads the files


def pipeline_config(tmp_path: Path, env: str, text: str, extra_env=None):
    (tmp_path / "config" / env).mkdir(parents=True, exist_ok=True)
    (tmp_path / "config" / env / "app.env").write_text(text, encoding="utf-8")
    return run_bash(
        PIPELINE_DEPLOY, ["read_config"], f"ENVIRONMENT={env}; read_config", tmp_path,
        ["ENVIRONMENT", "MOCK_STEPS", "TTS_VOICE", "REWRITE_MODEL", "DAILY_EPISODE_LIMIT",
         "API_SECRET_NAME", "STEP_SA", "WORKFLOW_SA", "ENTRY_SA",
         "FEED_SA", "FEED_TOKEN_SECRET", "UI_SA", "UI_API_SA"],
        extra_env,
    )


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_pipeline_deploy_reads_the_real_config_files(env, tmp_path):
    result = pipeline_config(tmp_path, env, read(REPO_ROOT / "config" / env / "app.env"))
    assert result.returncode == 0, result.stderr
    values = output_values(result)
    assert values["ENVIRONMENT"] == env
    for name, pattern in NAMES.items():
        assert values[name] == pattern.format(env=env)
    assert values["REWRITE_MODEL"] == "gemini-3.1-flash-lite"


def without_line(env: str, name: str) -> str:
    text = read(REPO_ROOT / "config" / env / "app.env")
    return "\n".join(line for line in text.splitlines() if not line.startswith(f"{name}=")) + "\n"


@pytest.mark.parametrize("name", [*NAMES, "TTS_VOICE", "DAILY_EPISODE_LIMIT"])
def test_pipeline_deploy_stops_when_a_variable_is_missing(name, tmp_path):
    result = pipeline_config(tmp_path, "dev", without_line("dev", name))
    if name in ("FEED_TOKEN_SECRET", "FEED_SA"):
        assert result.returncode == 0  # read by gcp-deploy.sh, accepted here
        return
    assert result.returncode == 1
    assert name in result.stderr and "config/dev/app.env" in result.stderr


def test_pipeline_deploy_is_not_fooled_by_a_value_inherited_from_the_shell(tmp_path):
    # The loading line exports the config values: a missing one must still be missing.
    result = pipeline_config(
        tmp_path, "dev", without_line("dev", "TTS_VOICE"),
        {"TTS_VOICE": "inherited", "ENTRY_SA": "inherited-account"},
    )
    assert result.returncode == 1
    assert "TTS_VOICE is missing" in result.stderr
    result = pipeline_config(tmp_path, "dev", without_line("dev", "ENTRY_SA"), {"ENTRY_SA": "inherited-account"})
    assert result.returncode == 1 and "ENTRY_SA" in result.stderr


@pytest.mark.parametrize(
    "bad, named",
    [
        ("STEP_SA=Step_Account", "STEP_SA"),
        ("WORKFLOW_SA=a", "WORKFLOW_SA"),
        ("API_SECRET_NAME=linkcast-api-secret-dev@x", "API_SECRET_NAME"),
        ("FEED_TOKEN_SECRET=feed_token", "FEED_TOKEN_SECRET"),
        ("export ENVIRONMENT=dev", "line"),
        ('FEED_TITLE="LinkCast (dev)', "line"),
        ("FEED_TITLE=LinkCast (dev)", "line"),
        ("UNKNOWN_NAME=1", "UNKNOWN_NAME"),
    ],
)
def test_pipeline_deploy_stops_on_an_invalid_line(bad, named, tmp_path):
    name = bad.split("=")[0].replace("export ", "")
    text = without_line("dev", name) + bad + "\n"
    result = pipeline_config(tmp_path, "dev", text)
    assert result.returncode == 1
    assert named in result.stderr and "config/dev/app.env" in result.stderr


def test_pipeline_deploy_accepts_optional_quotes_and_never_passes_them_on(tmp_path):
    text = without_line("dev", "STEP_SA").replace("TTS_VOICE=it-IT-Chirp3-HD-Sadachbia", 'TTS_VOICE="it-IT-Chirp3-HD-Sadachbia"')
    result = pipeline_config(tmp_path, "dev", text + 'STEP_SA="linkcast-step-dev"\n')
    assert result.returncode == 0, result.stderr
    values = output_values(result)
    assert values["STEP_SA"] == "linkcast-step-dev"
    assert values["TTS_VOICE"] == "it-IT-Chirp3-HD-Sadachbia"


def write_gcp_env(tmp_path: Path, text: str, env: str = "dev") -> None:
    (tmp_path / "config" / env).mkdir(parents=True, exist_ok=True)
    (tmp_path / "config" / env / "gcp.env").write_text(text, encoding="utf-8")


def pipeline_setup(tmp_path: Path, text: str):
    write_gcp_env(tmp_path, text)
    return run_bash(
        PIPELINE_DEPLOY, ["read_setup"], "ENVIRONMENT=dev; read_setup", tmp_path,
        ["PROJECT_ID", "REGION", "PIPELINE_BUCKET", "FEED_BUCKET", "IMAGE_REPO"],
    )


def test_pipeline_deploy_reads_gcp_env(tmp_path):
    result = pipeline_setup(tmp_path, VALID_GCP_ENV)
    assert result.returncode == 0, result.stderr
    values = output_values(result)
    assert values["PROJECT_ID"] == "my-project-1"
    assert values["FEED_BUCKET"] == "my-feed-bucket"
    assert values["IMAGE_REPO"] == "europe-west1-docker.pkg.dev/my-project-1/linkcast"


@pytest.mark.parametrize(
    "text, named",
    [
        (VALID_GCP_ENV.replace("REGION=europe-west1\n", ""), "REGION"),
        (VALID_GCP_ENV.replace("PROJECT_ID=my-project-1", "export PROJECT_ID=my-project-1"), "line 1"),
        (VALID_GCP_ENV.replace("PROJECT_ID=my-project-1", 'PROJECT_ID="my-project-1'), "line 1"),
        (VALID_GCP_ENV.replace("PROJECT_ID=my-project-1", 'PROJECT_ID="<PROJECT_ID>"'), "PROJECT_ID"),
        (VALID_GCP_ENV + "SA=linkcast-feed-dev\n", "SA"),
        (VALID_GCP_ENV + "IMAGE=x\n", "IMAGE"),
        (VALID_GCP_ENV + "NOTION_TOKEN_VALUE=x\n", "NOTION_TOKEN_VALUE"),
    ],
)
def test_pipeline_deploy_stops_on_a_bad_gcp_env(text, named, tmp_path):
    result = pipeline_setup(tmp_path, text)
    assert result.returncode == 1
    assert named in result.stderr and "gcp.env" in result.stderr


@pytest.mark.parametrize("setup", ["pipeline", "gcp"])
def test_an_old_gcp_env_with_the_digest_reader_values_is_accepted(setup, tmp_path):
    read_it = {"pipeline": pipeline_setup, "gcp": lambda path, text: gcp_setup(path, text)}[setup]
    result = read_it(tmp_path, VALID_GCP_ENV + OLD_GCP_LINES)
    assert result.returncode == 0, result.stderr
    assert output_values(result)["PROJECT_ID"] == "my-project-1"


@pytest.mark.parametrize("setup", ["pipeline", "gcp"])
def test_the_test_user_is_accepted_and_never_printed(setup, tmp_path):
    read_it = {"pipeline": pipeline_setup, "gcp": lambda path, text: gcp_setup(path, text)}[setup]
    result = read_it(tmp_path, VALID_GCP_ENV + 'TEST_USER="a+b%c@example.com"\n')
    assert result.returncode == 0, result.stderr
    assert "example.com" not in result.stdout + result.stderr


@pytest.mark.parametrize("path", [EXAMPLE, PROD_EXAMPLE], ids=ENVIRONMENTS)
def test_the_domains_are_empty_in_the_templates(path):
    values = env_values(path)
    assert [values[name] for name in DOMAIN_VARIABLES] == ["", "", ""]


def read_domains(tmp_path: Path, env: str, lines: str):
    write_gcp_env(tmp_path, VALID_GCP_ENV + lines, env)
    call = f'read_gcp_env "$PWD" {env} || die "$ENV_ERROR"'
    return run_bash(PIPELINE_DEPLOY, [], call, tmp_path, DOMAIN_VARIABLES)


@pytest.mark.parametrize("env", ENVIRONMENTS)
@pytest.mark.parametrize("name", DOMAIN_VARIABLES)
def test_the_reader_accepts_a_domain_an_empty_one_and_none(name, env, tmp_path):
    for lines, want in ((f'{name}="page.dev.example.com"\n', "page.dev.example.com"), (f'{name}=""\n', ""), ("", "")):
        result = read_domains(tmp_path, env, lines)
        assert result.returncode == 0, result.stderr
        assert output_values(result)[name] == want


@pytest.mark.parametrize("env", ENVIRONMENTS)
@pytest.mark.parametrize("name", DOMAIN_VARIABLES)
@pytest.mark.parametrize(
    "bad",
    ["https://page.example.com", "page.example.com/", "page.example.com:443", "page", "Page.example.com",
     "-page.example.com", "page..example.com", "page.example.com.", "a@example.com", "page example.com"],
)
def test_the_reader_refuses_what_is_not_a_host_name(name, env, bad, tmp_path):
    result = read_domains(tmp_path, env, f'{name}="{bad}"\n')
    assert result.returncode == 1
    assert name in result.stderr and f"config/{env}/gcp.env" in result.stderr
    assert bad not in result.stderr


def read_website(tmp_path: Path, lines: str):
    write_gcp_env(tmp_path, VALID_GCP_ENV + lines, "prod")
    call = 'read_gcp_env "$PWD" prod || die "$ENV_ERROR"'
    return run_bash(PIPELINE_DEPLOY, [], call, tmp_path, WEBSITE_VARIABLES)


@pytest.mark.parametrize(
    "name, value",
    [
        ("WEBSITE_SITE_ID", "my-site"),
        ("WEBSITE_DOMAIN", "example.com"),
        ("WEBSITE_REDIRECT_DOMAINS", "www.example.com"),
        ("WEBSITE_REDIRECT_DOMAINS", "www.example.com,example.org"),
    ],
)
def test_the_reader_accepts_the_website_variables(name, value, tmp_path):
    result = read_website(tmp_path, f'{name}="{value}"\n')
    assert result.returncode == 0, result.stderr
    assert output_values(result)[name] == value


@pytest.mark.parametrize(
    "name, bad",
    [
        ("WEBSITE_SITE_ID", "My Site"),
        ("WEBSITE_SITE_ID", "-my-site"),
        ("WEBSITE_SITE_ID", "a" * 31),
        ("WEBSITE_DOMAIN", "https://example.com"),
        ("WEBSITE_DOMAIN", "example.com,example.org"),
        ("WEBSITE_REDIRECT_DOMAINS", "a.example.com, b.example.com"),
        ("WEBSITE_REDIRECT_DOMAINS", "example.com,"),
        ("WEBSITE_REDIRECT_DOMAINS", "https://example.com"),
    ],
)
def test_the_reader_refuses_a_bad_website_value(name, bad, tmp_path):
    result = read_website(tmp_path, f'{name}="{bad}"\n')
    assert result.returncode == 1
    assert name in result.stderr and "config/prod/gcp.env" in result.stderr
    assert bad not in result.stderr


# --------------------------------------- gcp-deploy.sh reads the files


def gcp_config(tmp_path: Path, env: str, text: str, extra_env=None):
    (tmp_path / "config" / env).mkdir(parents=True, exist_ok=True)
    (tmp_path / "config" / env / "app.env").write_text(text, encoding="utf-8")
    return run_bash(
        GCP_DEPLOY, ["read_config"], f"ENVIRONMENT={env}; read_config", tmp_path,
        ["ENVIRONMENT", "SERVICE", "FEED_TITLE", "FEED_SA", "FEED_TOKEN_SECRET"], extra_env,
    )


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_gcp_deploy_reads_the_title_without_quotes_and_the_two_names(env, tmp_path):
    result = gcp_config(tmp_path, env, read(REPO_ROOT / "config" / env / "app.env"))
    assert result.returncode == 0, result.stderr
    values = output_values(result)
    assert values["FEED_TITLE"] == {"dev": "LinkCast (dev)", "prod": "LinkCast Pro"}[env]
    assert values["FEED_SA"] == f"linkcast-feed-{env}"
    assert values["FEED_TOKEN_SECRET"] == f"feed-token-{env}"
    assert values["SERVICE"] == f"linkcast-feed-{env}"


def test_gcp_deploy_needs_only_the_feed_variables(tmp_path):
    text = 'ENVIRONMENT=dev\nFEED_TITLE="LinkCast (dev)"\nFEED_SA=linkcast-feed-dev\nFEED_TOKEN_SECRET=feed-token-dev\n'
    assert gcp_config(tmp_path, "dev", text).returncode == 0


@pytest.mark.parametrize("name", ["FEED_TITLE", "FEED_SA", "FEED_TOKEN_SECRET"])
def test_gcp_deploy_stops_when_a_variable_is_missing_or_invalid(name, tmp_path):
    result = gcp_config(tmp_path, "dev", without_line("dev", name), {name: "inherited-value"})
    assert result.returncode == 1
    assert name in result.stderr and "config/dev/app.env" in result.stderr
    bad = {"FEED_TITLE": 'FEED_TITLE="LinkCast (dev)', "FEED_SA": "FEED_SA=Feed_Account",
           "FEED_TOKEN_SECRET": "FEED_TOKEN_SECRET=x"}[name]
    result = gcp_config(tmp_path, "dev", without_line("dev", name) + bad + "\n")
    # A line that is not NAME=value is named by its number, never shown.
    assert result.returncode == 1 and (name in result.stderr or " is not NAME=value" in result.stderr)


def gcp_setup(tmp_path: Path, text: str):
    write_gcp_env(tmp_path, text)
    return run_bash(
        GCP_DEPLOY, ["read_setup"], "ENVIRONMENT=dev; read_setup", tmp_path,
        ["PROJECT_ID", "REGION", "BUCKET_NAME", "IMAGE_REPO"],
    )


def test_gcp_deploy_reads_gcp_env_and_composes_the_image_address(tmp_path):
    result = gcp_setup(tmp_path, VALID_GCP_ENV)
    assert result.returncode == 0, result.stderr
    values = output_values(result)
    assert values["BUCKET_NAME"] == "my-feed-bucket"
    assert values["IMAGE_REPO"] == "europe-west1-docker.pkg.dev/my-project-1/linkcast/linkcast"


@pytest.mark.parametrize(
    "text, named",
    [
        (VALID_GCP_ENV.replace("BUCKET_NAME=my-feed-bucket\n", ""), "BUCKET_NAME"),
        (VALID_GCP_ENV.replace("PROJECT_ID=my-project-1", "export PROJECT_ID=my-project-1"), "line 1"),
        (VALID_GCP_ENV.replace("europe-west1", "Europe West"), "line 2"),
        (VALID_GCP_ENV + "SA=x\n", "SA"),
    ],
)
def test_gcp_deploy_stops_on_a_bad_gcp_env(text, named, tmp_path):
    result = gcp_setup(tmp_path, text)
    assert result.returncode == 1
    assert named in result.stderr and "gcp.env" in result.stderr


def test_gcp_deploy_no_longer_requires_the_image_line():
    text = read(GCP_DEPLOY)
    assert "seen_image" not in text and "the IMAGE line" not in text


# ------------------- the file of the requested environment, whatever the shell exports


def other(env: str) -> str:
    return "prod" if env == "dev" else "dev"


def exported_by_the_other_environment(env: str) -> dict[str, str]:
    """What the loading line of the other environment leaves in the shell."""
    return dict(config(other(env)))


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_pipeline_deploy_uses_the_file_of_its_argument_not_the_shell(env, tmp_path):
    result = pipeline_config(
        tmp_path, env, read(REPO_ROOT / "config" / env / "app.env"), exported_by_the_other_environment(env)
    )
    assert result.returncode == 0, result.stderr
    values = output_values(result)
    assert values["ENVIRONMENT"] == env
    assert values["DAILY_EPISODE_LIMIT"] == config(env)["DAILY_EPISODE_LIMIT"]
    assert values["TTS_VOICE"] == config(env)["TTS_VOICE"]
    for name, pattern in NAMES.items():
        assert values[name] == pattern.format(env=env), name


@pytest.mark.parametrize("env", ENVIRONMENTS)
@pytest.mark.parametrize("name", ["ENTRY_SA", "API_SECRET_NAME", "TTS_VOICE", "ENVIRONMENT"])
def test_pipeline_deploy_stops_when_the_file_lacks_what_the_shell_exports(env, name, tmp_path):
    result = pipeline_config(tmp_path, env, without_line(env, name), exported_by_the_other_environment(env))
    assert result.returncode == 1
    assert name in result.stderr


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_gcp_deploy_uses_the_file_of_its_argument_not_the_shell(env, tmp_path):
    result = gcp_config(
        tmp_path, env, read(REPO_ROOT / "config" / env / "app.env"), exported_by_the_other_environment(env)
    )
    assert result.returncode == 0, result.stderr
    values = output_values(result)
    assert values["FEED_SA"] == f"linkcast-feed-{env}"
    assert values["FEED_TOKEN_SECRET"] == f"feed-token-{env}"
    assert values["FEED_TITLE"] == config(env)["FEED_TITLE"]
    assert values["ENVIRONMENT"] == env


@pytest.mark.parametrize("env", ENVIRONMENTS)
@pytest.mark.parametrize("name", ["FEED_SA", "FEED_TOKEN_SECRET", "FEED_TITLE"])
def test_gcp_deploy_stops_when_the_file_lacks_what_the_shell_exports(env, name, tmp_path):
    result = gcp_config(tmp_path, env, without_line(env, name), exported_by_the_other_environment(env))
    assert result.returncode == 1
    assert name in result.stderr


@pytest.mark.parametrize("script", ["send-link.sh", "send-digest.sh"])
def test_the_send_scripts_use_only_the_files_of_the_user_folder(script):
    body = re.sub(r"^\s*#.*$", "", read(REPO_ROOT / "scripts" / script), flags=re.MULTILINE)
    assert "config/" not in body.replace("~/.config/linkcast", "").replace(".config/linkcast", "")
    assert not re.search(r"\bsource\b|\bFEED_TOKEN_SECRET\b|\bAPI_SECRET_NAME\b", body)


# ------------------------------------------ prod instructions, and the docs


REPEAT_FOR_PROD = re.compile(r"in place of `dev`|in the names|run again|again with `prod`|the same with `prod`")


def test_every_runbook_paragraph_that_repeats_the_commands_for_prod_loads_its_config():
    for path in sorted((REPO_ROOT / "infra").glob("*.md")):
        for paragraph in read(path).split("\n\n"):
            if "`prod`" in paragraph and REPEAT_FOR_PROD.search(paragraph):
                assert "config/prod/app.env" in paragraph, (path.name, paragraph[:120])
                assert "`prod` in place of `dev`" in paragraph, (path.name, paragraph[:120])


def test_the_prod_check_catches_a_paragraph_without_the_file():
    paragraph = "For `prod`, the same with `prod` in the names."
    assert REPEAT_FOR_PROD.search(paragraph) and "config/prod/app.env" not in paragraph


def test_the_account_column_and_the_docs_use_the_variables_not_the_names():
    # Service names (linkcast-entry-<env>, ...) stay; only the accounts are variables.
    table = read(REPO_ROOT / "docs" / "core-workflow.md")
    rows = re.findall(r"^\| `([^`]+)` \| `roles/", table, flags=re.MULTILINE)
    assert set(rows) == {"ENTRY_SA", "WORKFLOW_SA", "STEP_SA", "FEED_SA", "UI_SA", "UI_API_SA", "allUsers"}
    gcp = read(REPO_ROOT / "docs" / "gcp-project.md")
    assert not re.search(r"(?:[Ss]ervice accounts?|IAM roles of) [^\n]{0,12}`linkcast-", gcp)
    assert "`FEED_SA`" in gcp and "`ENTRY_SA`" in gcp


# ------------------------------------------------ --env of the deploy scripts (#288)

DEPLOY_SCRIPTS = {
    GCP_DEPLOY: (["parse_args"], []),
    PIPELINE_DEPLOY: (["parse_parts", "parse_args"], ["workflow"]),
}


def deploy_args(tmp_path: Path, script: Path, args: str, agents: int = 0):
    functions, _ = DEPLOY_SCRIPTS[script]
    return run_bash(script, functions, f"AGENTS={agents}; parse_args {args}", tmp_path, ["ENVIRONMENT"])


@pytest.mark.parametrize("script", DEPLOY_SCRIPTS, ids=lambda p: p.name)
@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_deploy_scripts_take_the_environment_from_env(script, env, tmp_path):
    args = " ".join(["--env", env, *DEPLOY_SCRIPTS[script][1]])
    result = deploy_args(tmp_path, script, args)
    assert result.returncode == 0, result.stderr
    assert output_values(result)["ENVIRONMENT"] == env


@pytest.mark.parametrize("script", DEPLOY_SCRIPTS, ids=lambda p: p.name)
@pytest.mark.parametrize("args", ["", "dev", "prod", "--env", "--env staging", "dev --env"])
def test_deploy_scripts_refuse_a_missing_or_unknown_env_and_the_old_form(script, args, tmp_path):
    rest = " ".join(DEPLOY_SCRIPTS[script][1])
    result = deploy_args(tmp_path, script, f"{args} {rest}")
    assert result.returncode == 1
    assert "usage: ./" in result.stderr and "--env dev|prod" in result.stderr


@pytest.mark.parametrize("script", DEPLOY_SCRIPTS, ids=lambda p: p.name)
def test_agents_mode_refuses_env_prod(script, tmp_path):
    args = " ".join(["--env", "prod", *DEPLOY_SCRIPTS[script][1]])
    result = deploy_args(tmp_path, script, args, agents=1)
    assert result.returncode == 1 and "dev only" in result.stderr


@pytest.mark.parametrize("script", DEPLOY_SCRIPTS, ids=lambda p: p.name)
@pytest.mark.parametrize("env,other", [("dev", "prod"), ("prod", "dev")])
def test_deploy_scripts_use_only_the_files_of_env(script, env, other, tmp_path):
    for name in ENVIRONMENTS:
        write_gcp_env(tmp_path, VALID_GCP_ENV.replace("PROJECT_ID=", f"PROJECT_ID={name}-"), name)
        (tmp_path / "config" / name / "app.env").write_text(
            read(REPO_ROOT / "config" / name / "app.env"), encoding="utf-8"
        )
    exported = {
        "PROJECT_ID": f"{other}-shell", "REGION": "other-region", "BUCKET_NAME": "other-bucket",
        **{name: value for name, value in config(other).items()},
    }
    result = run_bash(
        script, ["read_config", "read_setup"], f"ENVIRONMENT={env}; read_config; read_setup", tmp_path,
        ["PROJECT_ID", "REGION", "FEED_TITLE", "FEED_SA"], exported,
    )
    assert result.returncode == 0, result.stderr
    values = output_values(result)
    assert values["PROJECT_ID"].startswith(f"{env}-")
    assert values["FEED_SA"] == config(env)["FEED_SA"]
    assert values["FEED_TITLE"] == config(env)["FEED_TITLE"]


@pytest.mark.parametrize("script", DEPLOY_SCRIPTS, ids=lambda p: p.name)
def test_deploy_scripts_stop_when_the_files_of_env_are_missing(script, tmp_path):
    # The files of the other environment are there, and are not used.
    write_gcp_env(tmp_path, VALID_GCP_ENV, "dev")
    for call, named in (("read_config", "config/prod/app.env"), ("read_setup", "config/prod/gcp.env")):
        result = run_bash(script, [call], f"ENVIRONMENT=prod; {call}", tmp_path, [], {"PROJECT_ID": "shell"})
        assert result.returncode == 1 and named in result.stderr, result.stderr


def test_the_reader_accepts_the_billing_account_and_a_last_line_with_no_newline(tmp_path):
    write_gcp_env(tmp_path, 'PROJECT_ID="test-project"\nBILLING_ACCOUNT="x"\nREGION="europe-west1"', "prod")
    result = run_bash(
        PIPELINE_DEPLOY, [], 'read_gcp_env "$PWD" prod || die "$ENV_ERROR"', tmp_path, ["BILLING_ACCOUNT", "REGION"]
    )
    assert result.returncode == 0, result.stderr
    assert output_values(result) == {"BILLING_ACCOUNT": "x", "REGION": "europe-west1"}

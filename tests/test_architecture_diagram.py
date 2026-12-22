"""The diagram of docs/core-workflow.md names every component that is deployed or sends links."""

import html
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DIAGRAM = html.unescape((REPO_ROOT / "docs/diagrams/issue-111-core-workflow.svg").read_text(encoding="utf-8"))

# Named by the deploy scripts but left out of the diagram: the digest reader is turned off and will be removed.
NOT_DRAWN = {"linkcast-digest-reader"}


def scripts() -> str:
    return "".join((REPO_ROOT / name).read_text(encoding="utf-8") for name in ("gcp-deploy.sh", "pipeline-deploy.sh"))


def test_the_diagram_names_every_deployed_service():
    names = set(re.findall(r"(linkcast-[a-z]+(?:-[a-z]+)*)-\$\{ENVIRONMENT\}", scripts()))
    assert {"linkcast-feed", "linkcast-entry", "linkcast-episode", "linkcast-ui", "linkcast-ui-api"} <= names
    assert NOT_DRAWN <= names, "the deploy scripts no longer name it: remove the exception"
    missing = {name for name in names - NOT_DRAWN if f"{name}-<env>" not in DIAGRAM}
    assert not missing, missing


def test_the_diagram_names_every_step_and_sender():
    steps = {name.lower() for name in re.findall(r"STEP_URL_([A-Z0-9]+)", scripts())}
    assert len(steps) == 5
    for name in steps | {"Chrome extension", "Claude app", "scripts/send-link.sh", "Browser", "IAP"}:
        assert f">{name}" in DIAGRAM, name

"""The diagram of docs/core-workflow.md names every component that is deployed or sends links."""

import html
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DIAGRAM = html.unescape((REPO_ROOT / "docs/diagrams/issue-111-core-workflow.svg").read_text(encoding="utf-8"))


SCRIPT = (REPO_ROOT / "deploy.sh").read_text(encoding="utf-8")
# The parts of the deploy: every step, the workflow and every other service.
PARTS = re.search(r'^ALL_PARTS="(.*)"$', SCRIPT, flags=re.MULTILINE).group(1).split()


def test_the_diagram_names_every_deployed_service():
    names = {"linkcast-episode" if part == "workflow" else f"linkcast-{part}" for part in PARTS if ":" not in part}
    assert {"linkcast-feed", "linkcast-entry", "linkcast-episode", "linkcast-ui", "linkcast-ui-api"} <= names
    missing = {name for name in names if f"{name}-<env>" not in DIAGRAM}
    assert not missing, missing


def test_the_diagram_names_every_step_and_sender():
    steps = {part.removeprefix("step:") for part in PARTS if part.startswith("step:")}
    assert len(steps) == 5
    for name in steps | {"Chrome extension", "Claude app", "scripts/send-link.sh", "Browser", "IAP"}:
        assert f">{name}" in DIAGRAM, name

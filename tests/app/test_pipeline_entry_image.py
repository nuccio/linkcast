"""The entry loads the way its image does (#341): the path and the target of the ``CMD``.

It runs in a subprocess: the Functions Framework loads ``main.py`` with ``mcp`` and
``users`` as top-level modules, which must not reach the other tests.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = ROOT / "src/linkcast/pipeline/entry/Dockerfile"

PROGRAM = """
import sys
from unittest import mock

import functions_framework
from google.cloud import firestore
from google.cloud.workflows import executions_v1

target, source = sys.argv[1:]
with mock.patch.object(firestore, "Client"), mock.patch.object(executions_v1, "ExecutionsClient"):
    app = functions_framework.create_app(target, source)
    print(app.test_client().post("/links", json={}).status_code)
"""


def test_the_entry_of_the_image_refuses_a_request_with_no_token():
    text = DOCKERFILE.read_text(encoding="utf-8")
    target, source = re.search(r"functions_framework:create_app\('([^']+)', '([^']+)'\)", text).groups()
    assert source.startswith("/app/")
    environment = {
        "PATH": os.environ["PATH"],
        "ENVIRONMENT": "dev",
        "DAILY_EPISODE_LIMIT": "5",
        "DIGEST_MAX_ITEMS": "5",
        "BACKEND_ACCOUNT": "backend@example.com",
        "WORKFLOW": "projects/example/locations/example/workflows/example",
    }
    result = subprocess.run(
        [sys.executable, "-c", PROGRAM, target, str(ROOT / source.removeprefix("/app/"))],
        cwd=ROOT, env=environment, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split()[-1] == "401", result.stdout

"""The part shared by the five step services: the contract of a step.

``POST /`` with ``{"link_id", "input", "attempt", "params"}``: the step reads
the input file, writes ``<environment>/<step>/<link id>.txt`` and answers
``200`` with ``{"output": <object name>}``, or an error with ``{"error": <reason>}``.
A step writes nothing else: no status and no tracking. Error reasons never
contain the text of an article.
"""

import os
import re
from datetime import datetime, timezone

from flask import Flask, jsonify, request

LINK_ID = re.compile(r"\d{8}-\d{6}-[a-z0-9]{6}")
MOCK_FAIL = re.compile(r"mock_fail=([a-z0-9]+):(permanent|transient)")
REQUIRED = ("ENVIRONMENT", "MOCK_STEPS", "PIPELINE_BUCKET")


def read_config() -> dict[str, str]:
    """Read the variables of the service; refuse to start if one is missing."""
    missing = [name for name in REQUIRED if name not in os.environ]
    if missing:
        raise RuntimeError(f"missing environment variables: {', '.join(missing)}")
    return {name: os.environ[name] for name in REQUIRED}


def mock_step(
    step: str, link_id: str, attempt: int, text: str
) -> tuple[str, tuple[int, str] | None]:
    """Run a mock: the text with one more line, or the status and reason of an error.

    The request line, the first line of every file, starts with the URL.
    """
    url = text.split("\n", 1)[0].split(" ", 1)[0]
    for name, kind in MOCK_FAIL.findall(url):
        if name == step and kind == "permanent":
            return "", (422, f"mock_fail permanent at {step}")
        if name == step and attempt == 1:
            return "", (503, f"mock_fail transient at {step}")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"{text}\n{step} {link_id} {now} mock", None


def create_app(step: str, bucket=None) -> Flask:
    """Build the service of one step. ``bucket`` is a fake in the tests."""
    config = read_config()
    if bucket is None:
        from google.cloud import storage

        bucket = storage.Client().bucket(config["PIPELINE_BUCKET"])
    mocks = [name for name in config["MOCK_STEPS"].split(",") if name]
    prefix = config["ENVIRONMENT"] + "/"
    app = Flask(step)

    @app.post("/")
    def run():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="the body is not a JSON object"), 400
        link_id, source, attempt = body.get("link_id"), body.get("input"), body.get("attempt")
        if (
            not isinstance(link_id, str)
            or not LINK_ID.fullmatch(link_id)
            or not isinstance(source, str)
            or not source.startswith(prefix)
            or ".." in source
            or not isinstance(attempt, int)
        ):
            return jsonify(error="malformed request"), 422
        if step not in mocks:
            return jsonify(error=f"the real {step} step does not exist yet"), 501
        blob = bucket.blob(source)
        if not blob.exists():
            return jsonify(error="the input file does not exist"), 422
        text = blob.download_as_text()
        result, error = mock_step(step, link_id, attempt, text)
        if error:
            return jsonify(error=error[1]), error[0]
        output = f"{prefix}{step}/{link_id}.txt"
        bucket.blob(output).upload_from_string(result, content_type="text/plain")
        app.logger.info("%s %s done", step, link_id)
        return jsonify(output=output), 200

    return app

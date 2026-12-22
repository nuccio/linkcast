"""The part shared by the five step services: the contract of a step.

``POST /`` with ``{"link_id", "input", "attempt"}``: the step reads
the input file, writes ``<environment>/<step>/<link id>.txt`` and answers
``200`` with ``{"output": <object name>}`` (plus ``"metadata"``, flat numbers, booleans and short texts,
when the step sets ``ctx.metadata``), or an error with ``{"error": <reason>}``.
A real step writes its output only if it does not exist; when another attempt
wrote it first, the answer names that file. A step writes nothing else: no
status and no tracking. Error reasons never
contain the text of an article.
"""

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx
from google.api_core import exceptions as google_exceptions
from flask import Flask, jsonify, request

LINK_ID = re.compile(r"\d{8}-\d{6}-[a-z0-9]{6}")
MOCK_FAIL = re.compile(r"mock_fail=([a-z0-9]+):(permanent|transient)")
REQUIRED = ("ENVIRONMENT", "MOCK_STEPS", "PIPELINE_BUCKET")


TRANSIENT = (
    google_exceptions.TooManyRequests,
    google_exceptions.ServiceUnavailable,
    google_exceptions.InternalServerError,
    google_exceptions.DeadlineExceeded,
    google_exceptions.GatewayTimeout,
)
TRANSIENT += (httpx.TimeoutException, httpx.TransportError)


class StepError(Exception):
    """A failure of a real step: the HTTP status and a short reason without article text."""

    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status, self.reason = status, reason


@dataclass
class StepContext:
    """What a real step receives: the link, where it runs and the bucket."""

    link_id: str
    environment: str
    bucket: object
    input_name: str
    url: str
    brief: str
    # Numbers, booleans and short texts a real step records about the link; the
    # answer carries them as "metadata" and the workflow stores them in Firestore.
    metadata: dict = field(default_factory=dict)

    def read_input(self) -> bytes:
        return self.bucket.blob(self.input_name).download_as_bytes()

    def read_text(self, name: str, what: str) -> str | None:
        """The text of an object of the bucket, or None when it does not exist.

        A failure of the storage API is a ``StepError`` (see ``api_error``) that names ``what``.
        """
        try:
            return read_text(self.bucket, name)
        except google_exceptions.GoogleAPICallError as exc:
            raise api_error(exc, what) from None


def source_name(site: str | None, url: str) -> str:
    """The source of an article: the site name, else the host of the URL without ``www.``."""
    name = " ".join((site or "").split())
    if not name:
        try:
            name = (urlsplit(url).hostname or "").removeprefix("www.")
        except ValueError:
            name = ""
    return name


def read_text(bucket, name: str) -> str | None:
    """The text of an object, or None when it does not exist: the one rule for a missing file.

    Bytes that are not UTF-8 become the replacement character.
    """
    blob = bucket.blob(name)
    if not blob.exists():
        return None
    return blob.download_as_bytes().decode("utf-8", errors="replace")


def api_error(exc: Exception, what: str) -> StepError:
    """503 for a transient failure of an API or a download, 422 for anything else."""
    if isinstance(exc, TRANSIENT):
        return StepError(503, f"{what} unavailable")
    return StepError(422, f"{what} failed: {type(exc).__name__}")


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


def create_app(step: str, bucket=None, run=None, extension: str = "txt") -> Flask:
    """Build the service of one step.

    ``bucket`` is a fake in the tests. ``run`` is the real function of the step,
    called when the step is not in ``MOCK_STEPS``; it returns the bytes of the output.
    """
    config = read_config()
    if bucket is None:
        from google.cloud import storage

        bucket = storage.Client().bucket(config["PIPELINE_BUCKET"])
    mocks = [name for name in config["MOCK_STEPS"].split(",") if name]
    prefix = config["ENVIRONMENT"] + "/"
    app = Flask(step)

    @app.post("/")
    def handle():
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
            if run is None:
                return jsonify(error=f"the real {step} step does not exist yet"), 501
            return real_step(link_id)
        text = read_text(bucket, source)
        if text is None:
            return jsonify(error="the input file does not exist"), 422
        result, error = mock_step(step, link_id, attempt, text)
        if error:
            return jsonify(error=error[1]), error[0]
        output = f"{prefix}{step}/{link_id}.txt"
        bucket.blob(output).upload_from_string(result, content_type="text/plain")
        app.logger.info("%s %s done", step, link_id)
        return jsonify(output=output), 200

    def real_step(link_id):
        output = f"{prefix}{step}/{link_id}.{extension}"
        if bucket.blob(output).exists():
            return jsonify(output=output), 200
        request_name = f"{prefix}request/{link_id}.txt"
        request_text = read_text(bucket, request_name)
        if request_text is None:
            return jsonify(error="the request file does not exist"), 422
        first_line = request_text.split("\n", 1)[0]
        url, _, brief = first_line.partition(" ")
        source = request.get_json()["input"]
        context = StepContext(link_id, config["ENVIRONMENT"], bucket, source, url, brief)
        try:
            data = run(context)
        except StepError as error:
            app.logger.info("%s %s failed %s", step, link_id, error.status)
            return jsonify(error=error.reason), error.status
        content_type = "audio/mpeg" if extension == "mp3" else "text/plain; charset=utf-8"
        try:
            # Only if the object does not exist (generation 0): when another attempt of the step finished first,
            # its output wins and this attempt answers with it, so the next steps never read two different texts.
            bucket.blob(output).upload_from_string(data, content_type=content_type, if_generation_match=0)
        except google_exceptions.PreconditionFailed:
            app.logger.info("%s %s output already written", step, link_id)
            return jsonify(output=output), 200
        app.logger.info("%s %s done", step, link_id)
        if context.metadata:
            return jsonify(output=output, metadata=context.metadata), 200
        return jsonify(output=output), 200

    return app

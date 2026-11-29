"""``linkcast-entry``: a Cloud Run function that only starts the workflow.

``POST /links`` with ``{"url", "brief"}`` starts one execution of the workflow
and answers ``202`` with the execution id. It writes nothing and calls no step.
Errors: ``400`` for a malformed request, ``503`` when the execution could not
be started. ``401``/``403`` come from Cloud Run's IAM check, before this code.
"""

import json
import logging
import os
import re

import functions_framework

URL = re.compile(r"https?://[^\s/]+\S*")


def start_execution(workflow: str, argument: dict) -> str:
    """Start one execution and return its id."""
    from google.cloud.workflows import executions_v1

    execution = executions_v1.ExecutionsClient().create_execution(
        parent=workflow, execution={"argument": json.dumps(argument)}
    )
    return execution.name.rsplit("/", 1)[-1]


def handle(method: str, path: str, body, workflow: str) -> tuple[dict, int]:
    if method != "POST" or path != "/links":
        return {"error": "POST /links is the only route"}, 400
    if not isinstance(body, dict):
        return {"error": "the body is not a JSON object"}, 400
    url, brief = body.get("url"), body.get("brief")
    if not isinstance(url, str) or not URL.fullmatch(url):
        return {"error": "url must be an http or https address without spaces"}, 400
    if not isinstance(brief, str) or not brief.strip():
        return {"error": "brief is required"}, 400
    try:
        execution = start_execution(workflow, {"url": url, "brief": brief})
    except Exception as error:  # the caller may retry
        logging.error("could not start the execution: %s", type(error).__name__)
        return {"error": "could not start the execution"}, 503
    return {"execution": execution}, 202


@functions_framework.http
def entry(request):
    return handle(
        request.method,
        request.path,
        request.get_json(silent=True),
        os.environ["WORKFLOW"],
    )

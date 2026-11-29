"""``linkcast-entry``: a Cloud Run function that checks the daily limit and starts the workflow.

``POST /links`` with ``{"url", "brief"}`` counts the link against the daily
limit and starts one execution of the workflow, answering ``202`` with the
execution id. The checks run in this order: the request (``400``, not counted),
the daily counter (``429`` over the limit, no execution), then the start of the
execution (``503`` when it could not be started; the link stays counted). The
counter is the Firestore document ``daily_limits/<environment>-<YYYY-MM-DD>``,
one per environment and calendar day in Europe/Rome, incremented in a
transaction only while it is below ``DAILY_EPISODE_LIMIT``. ``401``/``403``
come from Cloud Run's IAM check, before this code. The function refuses to
start without ``ENVIRONMENT`` and ``DAILY_EPISODE_LIMIT``.
"""

import json
import logging
import os
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import functions_framework

URL = re.compile(r"https?://[^\s/]+\S*")
ROME = ZoneInfo("Europe/Rome")
ENVIRONMENTS = ("dev", "prod")
COUNTERS = "daily_limits"


def settings(environ) -> tuple[str, int]:
    """The environment and the daily limit; raises RuntimeError when either is invalid."""
    environment = environ.get("ENVIRONMENT", "")
    if environment not in ENVIRONMENTS:
        raise RuntimeError("ENVIRONMENT must be dev or prod")
    limit = environ.get("DAILY_EPISODE_LIMIT", "")
    if not re.fullmatch(r"[1-9][0-9]*", limit):
        raise RuntimeError("DAILY_EPISODE_LIMIT must be a positive integer")
    return environment, int(limit)


ENVIRONMENT, DAILY_EPISODE_LIMIT = settings(os.environ)


def counter_id(environment: str, now: datetime) -> str:
    """The id of the counter document: the environment and the day in Rome."""
    return f"{environment}-{now.astimezone(ROME):%Y-%m-%d}"


def take_slot(transaction, ref, limit: int) -> bool:
    """Inside a transaction: add one to the counter only while it is below the limit."""
    snapshot = ref.get(transaction=transaction)
    count = snapshot.get("count") if snapshot.exists else 0
    if count >= limit:
        return False
    transaction.set(
        ref,
        {"count": count + 1, "limit": limit, "updated": datetime.now(timezone.utc)},
    )
    return True


def count_link(document: str, limit: int) -> bool:
    """Count one link in the counter ``document``; False when the limit is reached."""
    from google.cloud import firestore

    client = firestore.Client()
    ref = client.collection(COUNTERS).document(document)
    return firestore.transactional(take_slot)(client.transaction(), ref, limit)


def start_execution(workflow: str, argument: dict) -> str:
    """Start one execution and return its id."""
    from google.cloud.workflows import executions_v1

    execution = executions_v1.ExecutionsClient().create_execution(
        parent=workflow, execution={"argument": json.dumps(argument)}
    )
    return execution.name.rsplit("/", 1)[-1]


def handle(
    method: str,
    path: str,
    body,
    workflow: str,
    environment: str,
    limit: int,
    now: datetime,
) -> tuple[dict, int]:
    if method != "POST" or path != "/links":
        return {"error": "POST /links is the only route"}, 400
    if not isinstance(body, dict):
        return {"error": "the body is not a JSON object"}, 400
    url, brief = body.get("url"), body.get("brief")
    if not isinstance(url, str) or not URL.fullmatch(url):
        return {"error": "url must be an http or https address without spaces"}, 400
    if not isinstance(brief, str) or not brief.strip():
        return {"error": "brief is required"}, 400
    document = counter_id(environment, now)
    try:
        counted = count_link(document, limit)
    except Exception as error:  # the caller may retry
        logging.error("could not check the daily limit: %s", type(error).__name__)
        return {"error": "could not check the daily limit"}, 503
    if not counted:
        logging.warning("daily limit of %d links reached for %s", limit, document)
        return {"error": f"daily limit of {limit} links reached"}, 429
    try:
        execution = start_execution(workflow, {"url": url, "brief": brief})
    except Exception as error:  # the caller may retry; the link stays counted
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
        ENVIRONMENT,
        DAILY_EPISODE_LIMIT,
        datetime.now(timezone.utc),
    )

"""``linkcast-entry-<env>``: a Cloud Run function that checks the token, counts the link and starts the workflow.

``POST /links`` with ``{"url", "brief"}`` (the brief is optional) and ``Authorization: Bearer <token>``
counts the link against the daily limit and starts one execution of the
workflow, answering ``202`` with the execution id. The function is public
(Cloud Run does no check): the checks run in this order: the token (``401``,
the same answer for a missing and a wrong one, before anything else), the
request (``400``, not counted),
the daily counter (``429`` over the limit, no execution), then the start of the
execution (``503`` when it could not be started; the link stays counted). The
counter is the Firestore document ``daily_limits/<environment>-<YYYY-MM-DD>``,
one per environment and calendar day in Europe/Rome, incremented in a
transaction only while it is below ``DAILY_EPISODE_LIMIT``. ``POST /retry`` (#15) with
``{"link_id", "update_time"}`` retries a failed link: same token, the two fields
checked, the same counter, and the workflow started with them; the workflow
goes on only if the link has not changed since ``update_time``. The token is the
secret named by ``API_SECRET_NAME`` in ``config/<environment>.env``, which Cloud Run gives to the
function as ``API_SECRET``; it only allows adding and retrying links. The last
route is ``POST /mcp`` (#200): the MCP route of the digest connector, with
the one tool ``send_links`` (``mcp.py``), behind the same token check. It takes
a list of links, at most ``DIGEST_MAX_ITEMS``, counts each against the same
daily limit and skips a URL already accepted the same day, recorded in the
Firestore document ``digest_links/<environment>-<YYYY-MM-DD>-<hash of the URL>``
written in the transaction of the counter. The function refuses to start without
``ENVIRONMENT``, ``DAILY_EPISODE_LIMIT``, ``DIGEST_MAX_ITEMS`` and ``API_SECRET``.
The token is never logged.
"""

import hashlib
import hmac
import json
import logging
import os
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import functions_framework

try:  # a package in the tests, a top-level module in the deployed function
    from . import mcp
except ImportError:
    import mcp

URL = re.compile(r"https?://[^\s/]+\S*")
# The form of the two fields of a retry: a link id and a Firestore timestamp.
LINK_ID = re.compile(r"\d{8}-\d{6}-[a-z0-9]{6}")
UPDATE_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,9})?Z")
ROME = ZoneInfo("Europe/Rome")
ENVIRONMENTS = ("dev", "prod")
COUNTERS = "daily_limits"
LINK_RECORDS = "digest_links"
DUPLICATE = "duplicate"


def settings(environ) -> tuple[str, int]:
    """The environment and the daily limit; raises RuntimeError when either is invalid."""
    environment = environ.get("ENVIRONMENT", "")
    if environment not in ENVIRONMENTS:
        raise RuntimeError("ENVIRONMENT must be dev or prod")
    limit = environ.get("DAILY_EPISODE_LIMIT", "")
    if not re.fullmatch(r"[1-9][0-9]*", limit):
        raise RuntimeError("DAILY_EPISODE_LIMIT must be a positive integer")
    return environment, int(limit)


def digest_max_items(environ) -> int:
    """The most links one MCP call may hold; raises RuntimeError when it is missing or invalid."""
    value = environ.get("DIGEST_MAX_ITEMS", "")
    if not re.fullmatch(r"[1-9][0-9]*", value):
        raise RuntimeError("DIGEST_MAX_ITEMS must be a positive integer")
    return int(value)


def api_secret(environ) -> str:
    """The API token; raises RuntimeError when it is missing or blank."""
    secret = environ.get("API_SECRET", "")
    if not secret.strip():
        raise RuntimeError("API_SECRET must be set")
    return secret


ENVIRONMENT, DAILY_EPISODE_LIMIT = settings(os.environ)
DIGEST_MAX_ITEMS = digest_max_items(os.environ)
API_SECRET = api_secret(os.environ)


def authorized(authorization: str | None, secret: str) -> bool:
    """True when the header is exactly ``Bearer <secret>``, compared in constant time."""
    expected = f"Bearer {secret}"
    return hmac.compare_digest((authorization or "").encode(), expected.encode())


def counter_id(environment: str, now: datetime) -> str:
    """The id of the counter document: the environment and the day in Rome."""
    return f"{environment}-{now.astimezone(ROME):%Y-%m-%d}"


def link_record_id(environment: str, now: datetime, url: str) -> str:
    """The id of the record of a link accepted today: the day and a hash, never the URL."""
    return f"{counter_id(environment, now)}-{hashlib.sha256(url.encode()).hexdigest()[:32]}"


def take_slot(transaction, ref, limit: int, record=None):
    """Inside a transaction: add one to the counter only while it is below the limit.

    With a ``record`` (the MCP route), a record that exists gives ``DUPLICATE``
    and nothing is counted; otherwise the record is written with the counter.
    """
    if record is not None and record.get(transaction=transaction).exists:
        return DUPLICATE
    snapshot = ref.get(transaction=transaction)
    count = snapshot.get("count") if snapshot.exists else 0
    if count >= limit:
        return False
    now = datetime.now(timezone.utc)
    transaction.set(ref, {"count": count + 1, "limit": limit, "updated": now})
    if record is not None:
        transaction.set(record, {"created": now})
    return True


def count_link(document: str, limit: int, record: str | None = None):
    """Count one link in the counter ``document``: True, False at the limit, ``DUPLICATE`` for a known record."""
    from google.cloud import firestore

    client = firestore.Client()
    ref = client.collection(COUNTERS).document(document)
    record_ref = client.collection(LINK_RECORDS).document(record) if record else None
    return firestore.transactional(take_slot)(client.transaction(), ref, limit, record_ref)


def release_link(record: str) -> None:
    """Delete the record of a link whose execution could not start, so a retry can start it."""
    from google.cloud import firestore

    firestore.Client().collection(LINK_RECORDS).document(record).delete()


def start_execution(workflow: str, argument: dict) -> str:
    """Start one execution and return its id."""
    from google.cloud.workflows import executions_v1

    execution = executions_v1.ExecutionsClient().create_execution(
        parent=workflow, execution={"argument": json.dumps(argument)}
    )
    return execution.name.rsplit("/", 1)[-1]


def check_link(url, brief) -> str | None:
    """Why a link is refused, or None. The one validation of ``POST /links`` and of the tool."""
    if not isinstance(url, str) or not URL.fullmatch(url):
        return "url must be an http or https address without spaces"
    # The brief is optional: it is not spoken, it goes into the episode notes (#191).
    if not isinstance(brief, str):
        return "brief must be a string"
    return None


def handle(
    method: str,
    path: str,
    body,
    workflow: str,
    environment: str,
    limit: int,
    now: datetime,
    authorization: str | None,
    secret: str,
    max_items: int = DIGEST_MAX_ITEMS,
):
    if not authorized(authorization, secret):
        return {"error": "unauthorized"}, 401
    if path == "/mcp":
        if method != "POST":
            return {"error": "POST is the only method of /mcp"}, 405, {"Allow": "POST"}
        send = lambda url, brief: send_one(url, brief, workflow, environment, limit, now)  # noqa: E731
        return mcp.handle(body, max_items, check_link, send)
    if method != "POST" or path not in ("/links", "/retry"):
        return {"error": "POST /links, POST /retry and POST /mcp are the only routes"}, 400
    if not isinstance(body, dict):
        return {"error": "the body is not a JSON object"}, 400
    if path == "/retry":
        argument = {"link_id": body.get("link_id"), "update_time": body.get("update_time")}
        forms = (LINK_ID, UPDATE_TIME)
        if not all(isinstance(v, str) and form.fullmatch(v) for v, form in zip(argument.values(), forms)):
            return {"error": "link_id or update_time is missing or malformed"}, 400
    else:
        argument = {"url": body.get("url"), "brief": body.get("brief", "")}
        reason = check_link(argument["url"], argument["brief"])
        if reason:
            return {"error": reason}, 400
    return count_and_start(argument, workflow, environment, limit, now)


def count_and_start(argument: dict, workflow: str, environment: str, limit: int, now: datetime):
    """Count one link against the daily limit and start its execution."""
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
        execution = start_execution(workflow, argument)
    except Exception as error:  # the caller may retry; the link stays counted
        logging.error("could not start the execution: %s", type(error).__name__)
        return {"error": "could not start the execution"}, 503
    return {"execution": execution}, 202


def send_one(url: str, brief: str, workflow: str, environment: str, limit: int, now: datetime):
    """One link of an MCP call: ``(outcome, execution id)``, the outcomes ``mcp.send_items`` knows."""
    document, record = counter_id(environment, now), link_record_id(environment, now, url)
    try:
        counted = count_link(document, limit, record)
    except Exception as error:
        logging.error("could not check the daily limit: %s", type(error).__name__)
        return "unavailable", ""
    if counted == DUPLICATE:
        return "duplicate", ""
    if not counted:
        logging.warning("daily limit of %d links reached for %s", limit, document)
        return "limit_reached", ""
    try:
        return "started", start_execution(workflow, {"url": url, "brief": brief})
    except Exception as error:  # the slot stays counted, the URL can be sent again
        logging.error("could not start the execution: %s", type(error).__name__)
        try:
            release_link(record)
        except Exception as release_error:
            logging.error("could not release the link record: %s", type(release_error).__name__)
        return "error", ""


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
        request.headers.get("Authorization"),
        API_SECRET,
        DIGEST_MAX_ITEMS,
    )

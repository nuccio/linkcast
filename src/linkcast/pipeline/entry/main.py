"""``linkcast-entry-<env>``: a Cloud Run service (Functions Framework) that finds the user of a token, counts the link and starts the workflow.

``POST /links`` with ``{"url", "brief"}`` (the brief is optional) and ``Authorization: Bearer <token>``
counts the link against the daily limit of the user and starts one execution of the
workflow, answering ``202`` with the execution id. The function is public
(Cloud Run does no check): the checks run in this order: the token (``401``,
the same answer for a missing and a wrong one, before anything else), the
request (``400``, not counted), the daily counter (``429`` over the limit, no
execution), then the start of the execution (``503`` when it could not be
started; the link stays counted). The token is a sending token or the sending
service token (``users.py``, #260); the user always comes from it, never from the
request. The one exception is the backend of the web page (#262), which sends
for the signed-in user: the header ``X-LinkCast-Backend`` holds a Google ID token
of its account (audience ``linkcast-entry-<env>``), and ``user_id`` of the body
names the user. With that header ``Authorization`` is never read, and ``/mcp``
refuses it. The limit is ``daily_limit`` of the user's entry, otherwise
``DAILY_EPISODE_LIMIT``. The counter is the Firestore document
``daily_limits/<user id>-<YYYY-MM-DD>``, one per user and calendar day in
Europe/Rome, incremented in a transaction only while it is below the limit.
``POST /retry`` (#15) with ``{"link_id", "update_time"}`` retries a failed link:
same token, the two fields checked, the link read (``404`` when it is missing or
not the user's, not counted), the same counter, and the workflow started with
them; the workflow goes on only if the link has not changed since
``update_time``. The last route is ``POST /mcp`` (#200): the MCP route of the
digest connector, with the one tool ``send_links`` (``mcp.py``), behind the same
token check. It takes a list of links, at most ``DIGEST_MAX_ITEMS``, counts each
against the same daily limit and skips a URL the user already had accepted the same
day, recorded in the Firestore document
``digest_links/<user id>-<YYYY-MM-DD>-<hash of the URL>`` written in the
transaction of the counter. A Firestore that cannot be read gives ``503`` and
nothing is counted or started. The function refuses to start without
``ENVIRONMENT``, ``DAILY_EPISODE_LIMIT``, ``DIGEST_MAX_ITEMS`` and
``BACKEND_ACCOUNT``. No token and no address is ever logged.
"""

import functools
import hashlib
import json
import logging
import os
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import functions_framework

try:  # a package in the tests, a top-level module in the image
    from . import mcp, users
except ImportError:
    import mcp
    import users

URL = re.compile(r"https?://[^\s/]+\S*")
# The form of the two fields of a retry: a link id and a Firestore timestamp.
LINK_ID = re.compile(r"\d{8}-\d{6}-[a-z0-9]{6}")
UPDATE_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,9})?Z")
# The one form of the header: the word, one space, the token.
BEARER = re.compile(r"Bearer (\S+)")
ROME = ZoneInfo("Europe/Rome")
ENVIRONMENTS = ("dev", "prod")
COUNTERS = "daily_limits"
LINK_RECORDS = "digest_links"
DUPLICATE = "duplicate"
UNCHECKED = {"error": "could not check the token"}, 503
UNAUTHORIZED = {"error": "unauthorized"}, 401
# The wait for Google's public keys.
KEYS_TIMEOUT_SECONDS = 10
# The clocks of the caller and of the entry may differ slightly.
CLOCK_SKEW_SECONDS = 30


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


def backend_account(environ) -> str:
    """The account of the backend of the page; raises RuntimeError when it is missing."""
    value = environ.get("BACKEND_ACCOUNT", "").strip()
    if not value:
        raise RuntimeError("BACKEND_ACCOUNT is required")
    return value


ENVIRONMENT, DAILY_EPISODE_LIMIT = settings(os.environ)
BACKEND_ACCOUNT = backend_account(os.environ)
DIGEST_MAX_ITEMS = digest_max_items(os.environ)


def counter_id(user_id: str, now: datetime) -> str:
    """The id of the counter document: the user id (it starts with the environment) and the day in Rome."""
    return f"{user_id}-{now.astimezone(ROME):%Y-%m-%d}"


def link_record_id(user_id: str, now: datetime, url: str) -> str:
    """The id of the record of a link accepted today: the counter and a hash, never the URL."""
    return f"{counter_id(user_id, now)}-{hashlib.sha256(url.encode()).hexdigest()[:32]}"


def find_user(environment: str, token: str):
    """The user of this sending token, or None; an error of Firestore is raised."""
    from google.cloud import firestore

    return users.find(firestore.Client(), environment, "sending", token)


def find_by_id(environment: str, user_id):
    """The entry with this id, or None; an error of Firestore is raised."""
    from google.cloud import firestore

    return users.get(firestore.Client(), environment, user_id)


def is_backend(token: str, environment: str) -> bool:
    """Whether this is a Google ID token of the backend for this entry.

    Raises ``TransportError`` when Google's keys cannot be read.
    """
    from google.auth import exceptions
    from google.auth.transport import requests
    from google.oauth2 import id_token

    if not token:
        return False
    transport = functools.partial(requests.Request(), timeout=KEYS_TIMEOUT_SECONDS)
    try:
        claims = id_token.verify_oauth2_token(
            token, transport, f"linkcast-entry-{environment}", clock_skew_in_seconds=CLOCK_SKEW_SECONDS
        )
    except exceptions.TransportError:
        raise
    except (ValueError, exceptions.GoogleAuthError):
        return False
    return claims.get("email_verified") is True and claims.get("email") == BACKEND_ACCOUNT


def read_link(link_id: str) -> dict | None:
    """The fields of a link, or None; an error of Firestore is raised."""
    from google.cloud import firestore

    snapshot = firestore.Client().collection("links").document(link_id).get(**users.call_options())
    return snapshot.to_dict() if snapshot.exists else None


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
    max_items: int = DIGEST_MAX_ITEMS,
    backend_token: str | None = None,
):
    """Answer one request; ``limit`` is the default of a user with none of their own.

    ``backend_token`` is the header of the backend, None when the request has none.
    """
    try:
        if backend_token is not None:
            user = user_named_by_the_backend(backend_token, path, body, environment)
        else:
            header = BEARER.fullmatch(authorization or "")
            user = find_user(environment, header.group(1)) if header else None
    except Exception as error:  # the caller may retry
        logging.error("could not check the token: %s", type(error).__name__)
        return UNCHECKED
    if user is None:
        return UNAUTHORIZED
    limit = users.daily_limit(user.data, limit)
    if path == "/mcp":
        if method != "POST":
            return {"error": "POST is the only method of /mcp"}, 405, {"Allow": "POST"}
        send = lambda url, brief: send_one(url, brief, workflow, user.id, limit, now)  # noqa: E731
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
        try:
            link = read_link(argument["link_id"])
        except Exception as error:
            logging.error("could not read the link: %s", type(error).__name__)
            return UNCHECKED
        # A link of another user, or with no user, is answered like a missing one.
        if not link or link.get("environment") != environment or link.get("user") != user.email:
            return {"error": "link not found"}, 404
    else:
        url, brief = body.get("url"), body.get("brief", "")
        reason = check_link(url, brief)
        if reason:
            return {"error": reason}, 400
        argument = {"url": url, "brief": brief, "user_id": user.id}
    return count_and_start(argument, workflow, user.id, limit, now)


def user_named_by_the_backend(token: str, path: str, body, environment: str):
    """The active user that the backend names in ``user_id``, or None; ``/mcp`` is for sending tokens only."""
    if path == "/mcp" or not is_backend(token, environment):
        return None
    user = find_by_id(environment, body.get("user_id") if isinstance(body, dict) else None)
    return user if user is not None and user.active else None


def count_and_start(argument: dict, workflow: str, user_id: str, limit: int, now: datetime):
    """Count one link against the daily limit of the user and start its execution."""
    try:
        counted = count_link(counter_id(user_id, now), limit)
    except Exception as error:  # the caller may retry
        logging.error("could not check the daily limit: %s", type(error).__name__)
        return {"error": "could not check the daily limit"}, 503
    if not counted:
        logging.warning("daily limit of %d links reached", limit)
        return {"error": f"daily limit of {limit} links reached"}, 429
    try:
        execution = start_execution(workflow, argument)
    except Exception as error:  # the caller may retry; the link stays counted
        logging.error("could not start the execution: %s", type(error).__name__)
        return {"error": "could not start the execution"}, 503
    return {"execution": execution}, 202


def send_one(url: str, brief: str, workflow: str, user_id: str, limit: int, now: datetime):
    """One link of an MCP call: ``(outcome, execution id)``, the outcomes ``mcp.send_items`` knows."""
    document, record = counter_id(user_id, now), link_record_id(user_id, now, url)
    try:
        counted = count_link(document, limit, record)
    except Exception as error:
        logging.error("could not check the daily limit: %s", type(error).__name__)
        return "unavailable", ""
    if counted == DUPLICATE:
        return "duplicate", ""
    if not counted:
        logging.warning("daily limit of %d links reached", limit)
        return "limit_reached", ""
    try:
        return "started", start_execution(workflow, {"url": url, "brief": brief, "user_id": user_id})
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
        DIGEST_MAX_ITEMS,
        request.headers.get("X-LinkCast-Backend"),
    )

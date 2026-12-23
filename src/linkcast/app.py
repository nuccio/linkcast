"""The Flask application: the token-protected routes and one log line per request.

Each user has a feed token of their own (#260): the service finds the user by the
hash of the token in the Firestore collection ``users`` (``users.py``), at every
request, and serves only the episodes of the links of that user (``links``). Every
refusal is the same ``404``. A Firestore that cannot be read is a ``503``, so that
a podcast app neither drops the feed nor the episodes.
"""

import logging
import os
import re
import sys
from dataclasses import dataclass

from flask import Flask, Response, request

from linkcast.feed import build_feed
from linkcast.pipeline.entry import users
from linkcast.storage import (
    DEFAULT_COVER_FILE,
    AudioStorage,
    file_content_type,
    is_valid_name,
)

logger = logging.getLogger("linkcast")

# The folder of an environment in the bucket: the service reads one of them only.
AUDIO_PREFIXES = ("dev/", "prod/")
DEFAULT_PORT = 8080
# The route names of the request log and of the error log: one list, so they agree.
ROUTES = ("feed", "episode", "transcript", "file")
# The file of the checks of the deploy (infra/test-episode.mp3): no link, in no feed,
# served by the MP3 route under any active token, as the cover.
TEST_EPISODE = "test-episode"
# A name of a link id is far shorter; a longer one is never a document id.
MAX_NAME_LENGTH = 100
RETRY_AFTER_SECONDS = "60"


@dataclass(frozen=True)
class Config:
    audio_bucket: str
    audio_prefix: str
    feed_title: str
    port: int = DEFAULT_PORT
    cover_file: str = DEFAULT_COVER_FILE

    @classmethod
    def from_env(cls, environ=None) -> "Config":
        environ = os.environ if environ is None else environ
        bucket = environ.get("AUDIO_BUCKET", "")
        if not bucket:
            raise ValueError("AUDIO_BUCKET is required")
        prefix = environ.get("AUDIO_PREFIX", "")
        if prefix not in AUDIO_PREFIXES:
            raise ValueError("AUDIO_PREFIX is required and must be dev/ or prod/")
        title = environ.get("FEED_TITLE", "").strip()
        if not title:
            raise ValueError("FEED_TITLE is required")
        cover_file = environ.get("COVER_FILE", DEFAULT_COVER_FILE)
        if file_content_type(cover_file) is None:
            raise ValueError("COVER_FILE must be a plain file name ending in .png")
        return cls(
            audio_bucket=bucket,
            audio_prefix=prefix,
            feed_title=title,
            port=int(environ.get("PORT") or DEFAULT_PORT),
            cover_file=cover_file,
        )


def _clean(value: str, limit: int = 200) -> str:
    """Make a header value safe for a one-line log."""
    return re.sub(r"[^\x20-\x7e]", "?", value)[:limit]


def _not_found() -> Response:
    return Response("Not Found\n", status=404, mimetype="text/plain")


# "/feed/<segment>" with repeated slashes, an encoded slash and any case; the
# segment ends at a slash, an encoded slash, a quote, a space or a query.
_FEED_SEGMENT = re.compile(
    r"/+feed(?:/|%2f)+(?:(?!%2f)[^/\s'\"?])+",
    re.IGNORECASE,
)


class RedactFeedPath(logging.Filter):
    """Redact the segment after ``/feed/``, a feed token, in a log record.

    Message and arguments are redacted, whatever the segment holds.
    """

    def _redact(self, value):
        if not isinstance(value, str):
            return value
        return _FEED_SEGMENT.sub("/feed/<redacted>", value)

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self._redact(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(self._redact(a) for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: self._redact(v) for k, v in record.args.items()}
        return True


class _Unavailable(Exception):
    """Firestore could not be read; the message is the name of its error."""


class _App(Flask):
    """Flask whose error log never contains the request path (it holds the token)."""

    def log_exception(self, exc_info):
        route = request.endpoint if request.endpoint in ROUTES else "other"
        logger.error("error route=%s exception=%s", route, exc_info[0].__name__)


def _guarded(chunks, route: str):
    """Yield the chunks; if reading fails, log without path or token and stop."""
    try:
        yield from chunks
    except Exception as error:
        logger.error("error route=%s exception=%s", route, type(error).__name__)


def create_app(
    config: Config | None = None, storage: AudioStorage | None = None, database=None
) -> Flask:
    """Create the application; ``config``, ``storage`` and ``database`` are injected by the tests."""
    config = config or Config.from_env()
    storage = storage or AudioStorage.from_bucket_name(config.audio_bucket, config.audio_prefix)
    if database is None:
        from google.cloud import firestore

        database = firestore.Client()
    environment = config.audio_prefix.rstrip("/")
    if not logger.handlers and not logging.getLogger().handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)

    gunicorn_error = logging.getLogger("gunicorn.error")
    for old in [f for f in gunicorn_error.filters if isinstance(f, RedactFeedPath)]:
        gunicorn_error.removeFilter(old)
    gunicorn_error.addFilter(RedactFeedPath())

    app = _App(__name__, static_folder=None)
    # No redirect for a doubled slash: it would answer before the token check.
    app.url_map.merge_slashes = False

    def read(call):
        """Run one Firestore read; any failure of it becomes a 503."""
        try:
            return call()
        except Exception as error:
            raise _Unavailable(type(error).__name__) from None

    def find_user(token: str):
        return read(lambda: users.find(database, environment, "feed", token))

    def episode_names(user) -> set[str]:
        """The names of the episodes of this user: the ids of their links."""
        from google.cloud.firestore_v1.base_query import FieldFilter

        query = (
            database.collection("links")
            .where(filter=FieldFilter("user", "==", user.email))
            .where(filter=FieldFilter("environment", "==", environment))
            .select(["environment"])
        )
        return read(lambda: {s.id for s in query.stream(**users.call_options())})

    def is_of(user, name: str) -> bool:
        """Whether the link of this name is a link of this user, in this environment."""
        document = database.collection("links").document(name)
        snapshot = read(lambda: document.get(**users.call_options()))
        if not snapshot.exists:
            return False
        data = snapshot.to_dict()
        return data.get("user") == user.email and data.get("environment") == environment

    def usable_name(name: str) -> bool:
        return is_valid_name(name) and len(name) <= MAX_NAME_LENGTH

    @app.get("/feed/<token>/feed.xml", endpoint="feed", provide_automatic_options=False)
    def feed(token: str):
        user = find_user(token)
        if user is None:
            return _not_found()
        names = episode_names(user)
        body = build_feed(
            [e for e in storage.list_episodes() if e.name in names],
            f"https://{request.host}",
            token,
            config.feed_title,
            config.cover_file,
        )
        return Response(body, mimetype="application/rss+xml")

    @app.get(
        "/feed/<token>/episodes/<name>.mp3", endpoint="episode", provide_automatic_options=False
    )
    def episode(token: str, name: str):
        user = find_user(token)
        if user is None or not usable_name(name):
            return _not_found()
        if name != TEST_EPISODE and not is_of(user, name):
            return _not_found()
        size = storage.get_size(name)
        if size is None:
            return _not_found()
        headers = {"Accept-Ranges": "bytes"}
        byte_range = request.range
        start, end, status = 0, size - 1, 200
        if byte_range is not None and byte_range.units == "bytes":
            bounds = byte_range.range_for_length(size)
            if bounds is None or size == 0:
                headers["Content-Range"] = f"bytes */{size}"
                return Response(status=416, headers=headers)
            start, end = bounds[0], bounds[1] - 1
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        headers["Content-Length"] = str(max(end - start + 1, 0))
        if request.method == "HEAD" or size == 0:
            return Response(status=status, mimetype="audio/mpeg", headers=headers)
        return Response(
            _guarded(storage.iter_range(name, start, end), "episode"),
            status=status,
            mimetype="audio/mpeg",
            headers=headers,
            direct_passthrough=True,
        )

    @app.get(
        "/feed/<token>/episodes/<name>.vtt",
        endpoint="transcript",
        provide_automatic_options=False,
    )
    def transcript(token: str, name: str):
        # Order: token, then name, then the link, then the bucket (existence, size
        # cap). The text is third-party article text: under the token of its user only.
        user = find_user(token)
        if user is None or not usable_name(name) or not is_of(user, name):
            return _not_found()
        data = storage.get_transcript(name)
        if data is None:
            return _not_found()
        headers = {
            "Content-Length": str(len(data)),
            "Cache-Control": "private, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        }
        mimetype = "text/vtt"
        if request.method == "HEAD":
            return Response(status=200, mimetype=mimetype, headers=headers)
        return Response(data, mimetype=mimetype, headers=headers)

    @app.get("/feed/<token>/<file>", endpoint="file", provide_automatic_options=False)
    def file(token: str, file: str):
        # Order: token, then name and allow-list, then the bucket (existence, size cap).
        if find_user(token) is None:
            return _not_found()
        content_type = file_content_type(file)
        if content_type is None:
            return _not_found()
        data = storage.get_file(file)
        if data is None:
            return _not_found()
        headers = {
            "Content-Length": str(len(data)),
            "Cache-Control": "private, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        }
        if request.method == "HEAD":
            return Response(status=200, mimetype=content_type, headers=headers)
        return Response(data, mimetype=content_type, headers=headers)

    @app.errorhandler(_Unavailable)
    def unavailable(error):
        route = request.endpoint if request.endpoint in ROUTES else "other"
        logger.error("error route=%s exception=%s", route, error)
        return Response(status=503, headers={"Retry-After": RETRY_AFTER_SECONDS})

    # Every other address, and a method other than GET or HEAD on a valid
    # one, gets the same 404, so nothing tells a stranger the address exists.
    @app.errorhandler(500)
    def server_error(_error):
        return Response("Internal Server Error\n", status=500, mimetype="text/plain")

    @app.errorhandler(404)
    @app.errorhandler(405)
    def not_found(_error):
        return _not_found()

    @app.after_request
    def finish(response: Response) -> Response:
        response.headers["X-Robots-Tag"] = "noindex"
        # Route name, status, size and user agent only: never the path or the token.
        route = request.endpoint if request.endpoint in ROUTES else "other"
        size = response.headers.get("Content-Length", "-")
        agent = _clean(request.headers.get("User-Agent", "-"))
        logger.info("request route=%s status=%d size=%s user_agent=%s", route, response.status_code, size, agent)
        return response

    return app

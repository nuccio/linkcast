"""``linkcast-ui-api-<env>``: lists, adds, retries, deletes and plays the links.

Run with gunicorn `linkcast.ui.backend.app:create_app()`. It is private: Cloud
Run lets only the frontend call it. It answers data and codes, never texts of
the page. It never starts a run itself: it asks the entry function, which
validates and counts.

The page is the maintainer's only (#260): ``API_SECRET`` holds the sending
service token, and every route finds its user by the hash of it, at each request,
and reaches only the links of that user. With no active user for it, or with a
Firestore that cannot be read, the answer is ``503`` and no link is shown.
"""

import os
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx
from flask import Response, jsonify, request
from google.api_core import exceptions as google_exceptions

from linkcast.pipeline.entry import users
from linkcast.pipeline.step import LINK_ID
from linkcast.storage import AudioStorage
from linkcast.ui.backend.links import Links, state
from linkcast.ui.web import guarded, logger, new_app

REQUIRED = ("ENVIRONMENT", "PIPELINE_BUCKET", "FEED_BUCKET", "ENTRY_URL", "API_SECRET", "DAILY_EPISODE_LIMIT")


@dataclass(frozen=True)
class Config:
    environment: str
    pipeline_bucket: str
    feed_bucket: str
    entry_url: str
    api_secret: str
    daily_limit: int

    @classmethod
    def from_env(cls, environ=None) -> "Config":
        environ = os.environ if environ is None else environ
        missing = [name for name in REQUIRED if not environ.get(name, "").strip()]
        if missing:
            raise RuntimeError(f"missing environment variables: {', '.join(missing)}")
        if environ["ENVIRONMENT"] not in ("dev", "prod"):
            raise RuntimeError("ENVIRONMENT must be dev or prod")
        return cls(
            environ["ENVIRONMENT"],
            environ["PIPELINE_BUCKET"],
            environ["FEED_BUCKET"],
            environ["ENTRY_URL"].rstrip("/"),
            environ["API_SECRET"],
            int(environ["DAILY_EPISODE_LIMIT"]),
        )


def _error(code: str, status: int):
    return jsonify(error=code), status


def _daily_limit(response) -> bool:
    """Whether a 429 is the daily limit of the entry, not a busy instance."""
    try:
        reason = response.json()["error"]
        return reason.startswith("daily limit of ") and reason.endswith(" links reached")
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def create_app(config: Config | None = None, links: Links | None = None, audio=None, http=None, database=None):
    """The application; the tests inject the configuration and fake clients."""
    config = config or Config.from_env()
    if links is None:
        from google.cloud import firestore, storage

        client = storage.Client()
        feed_bucket = client.bucket(config.feed_bucket)
        database = firestore.Client()
        links = Links(database, client.bucket(config.pipeline_bucket), feed_bucket, config.environment)
        audio = AudioStorage(feed_bucket, f"{config.environment}/")
    http = http or httpx.Client(timeout=30)

    app = new_app(__name__, lambda: _error("unavailable", 503), static_folder=None)

    def maintainer():
        """The user of the service token, or None; an error of Firestore is raised."""
        user = users.find(database, config.environment, "sending", config.api_secret)
        if user is None:
            logger.error("no active user for the service token")
        return user

    def ask_entry(path: str, body: dict):
        """Send a link to the entry and turn its answer into the one of this service."""
        try:
            response = http.post(
                config.entry_url + path,
                json=body,
                headers={"Authorization": f"Bearer {config.api_secret}"},
            )
        except httpx.HTTPError as exc:
            logger.error("entry call failed exception=%s", type(exc).__name__)
            return _error("unavailable", 503)
        if response.status_code == 202:
            return "", 202
        if response.status_code == 429 and _daily_limit(response):
            return _error("daily_limit", 429)
        if response.status_code == 404 and path == "/retry":
            return _error("not_found", 404)
        if response.status_code == 400 and path == "/links":
            return _error("invalid_url", 400)
        logger.warning("entry answered status=%d", response.status_code)
        return _error("unavailable", 503)

    @app.get("/links")
    def list_links():
        user = maintainer()
        if user is None:
            return _error("unavailable", 503)
        number, pages, running, rows = links.page(request.args.get("page", 1, type=int), user.email)
        limit = users.daily_limit(user.data, config.daily_limit)
        return jsonify(page=number, pages=pages, daily_limit=limit, in_progress=running, links=rows)

    @app.post("/links")
    def add():
        if maintainer() is None:
            return _error("unavailable", 503)
        body = request.get_json(silent=True)
        url = body.get("url") if isinstance(body, dict) else None
        return ask_entry("/links", {"url": url})

    @app.post("/links/<link_id>/retry")
    def retry(link_id: str):
        user = maintainer()
        if user is None:
            return _error("unavailable", 503)
        snapshot = links.get(link_id, user.email)
        if snapshot is None:
            return _error("not_found", 404)
        if state(snapshot.to_dict(), datetime.now(timezone.utc))[0] != "failed":
            return _error("not_failed", 409)
        return ask_entry("/retry", {"link_id": link_id, "update_time": snapshot.update_time.rfc3339()})

    @app.delete("/links/<link_id>")
    def delete(link_id: str):
        user = maintainer()
        if user is None:
            return _error("unavailable", 503)
        try:
            snapshot = links.get(link_id, user.email)
            if snapshot is None:
                return "", 204
            if state(snapshot.to_dict(), datetime.now(timezone.utc))[0] == "in_progress":
                return _error("in_progress", 409)
            links.delete(snapshot)
        except google_exceptions.FailedPrecondition:
            return _error("changed", 409)
        except google_exceptions.NotFound:
            return "", 204
        except Exception as error:
            logger.error("deletion failed exception=%s", type(error).__name__)
            return _error("incomplete", 503)
        return "", 204

    @app.get("/links/<link_id>/audio")
    def play(link_id: str):
        user = maintainer()
        if user is None:
            return _error("unavailable", 503)
        # The link first: a link of another user is as one that does not exist.
        size = audio.get_size(link_id) if links.get(link_id, user.email) else None
        if size is None:
            return _error("not_found", 404)
        headers = {"Accept-Ranges": "bytes"}
        byte_range = request.range
        start, end, status = 0, size - 1, 200
        if byte_range is not None and byte_range.units == "bytes":
            bounds = byte_range.range_for_length(size)
            if bounds is None or size == 0:
                return Response(status=416, headers={**headers, "Content-Range": f"bytes */{size}"})
            start, end, status = bounds[0], bounds[1] - 1, 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        headers["Content-Length"] = str(max(end - start + 1, 0))
        chunks = guarded(audio.iter_range(link_id, start, end)) if size else b""
        return Response(chunks, status=status, mimetype="audio/mpeg", headers=headers, direct_passthrough=True)

    return app

"""``linkcast-ui-api-<env>``: who is signed in, and their links, tokens and texts.

Run with gunicorn `linkcast.ui.backend.app:create_app()`. It is private: Cloud
Run lets only the frontend call it. It answers data and codes, never texts of
the page. It never starts a run itself: it asks the entry function, which
validates and counts.

Every request carries in ``X-LinkCast-Identity`` the assertion that IAP signed
(``identity.py``), and this service alone decides from it who is signed in
(#262): ``401`` without a valid one, ``403`` for a revoked user. A route reaches
only the links of that user, and only ``POST /user`` creates one, with its welcome
episode (``linkcast.welcome``, #267), whose link is the address of the page,
``PAGE_URL``, when there is one. To the entry it
proves its own identity (``X-LinkCast-Backend``) and names the user; it holds no
secret. With Google's keys or Firestore unreadable the answer is ``503``.
Once the identity is valid, every answer names the verified address in
``X-LinkCast-Address``, percent-encoded, for the menu of the page (#354); it is
never logged.
"""

import functools
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote

import httpx
from flask import Response, g, jsonify, request
from google.api_core import exceptions as google_exceptions
from google.auth import exceptions as auth_exceptions

from linkcast import welcome
from linkcast.pipeline import sections
from linkcast.pipeline.entry import users
from linkcast.storage import AudioStorage
from linkcast.ui.backend import identity
from linkcast.ui.backend.links import Links, state
from linkcast.ui.web import guarded, logger, metadata_token, new_app

REQUIRED = ("ENVIRONMENT", "PIPELINE_BUCKET", "FEED_BUCKET", "ENTRY_URL", "IAP_AUDIENCE", "DAILY_EPISODE_LIMIT")


@dataclass(frozen=True)
class Config:
    environment: str
    pipeline_bucket: str
    feed_bucket: str
    entry_url: str
    iap_audience: str
    daily_limit: int
    page_url: str = ""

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
            environ["IAP_AUDIENCE"].strip(),
            int(environ["DAILY_EPISODE_LIMIT"]),
            environ.get("PAGE_URL", "").strip(),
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


# The entry asks for the address of the account, which only the full form holds.
entry_token = functools.partial(metadata_token, format="full")


def create_app(
    config: Config | None = None, links: Links | None = None, audio=None, http=None, database=None,
    token=entry_token, feed_bucket=None,
):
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

    @app.before_request
    def signed_in():
        """Who is signed in, in ``g``: the address, and the user when there is one."""
        try:
            address = identity.address_of(request.headers.get("X-LinkCast-Identity", ""), config.iap_audience)
        except auth_exceptions.TransportError as error:
            logger.error("identity not checked exception=%s", type(error).__name__)
            return _error("unavailable", 503)
        if address is None:
            return _error("unauthorized", 401)
        g.address = address
        user = users.get(database, config.environment, users.user_id(config.environment, address))
        if user is not None and not user.active:
            return _error("revoked", 403)
        g.user = user

    @app.after_request
    def name_the_account(response: Response) -> Response:
        if "address" in g:
            response.headers["X-LinkCast-Address"] = quote(g.address, safe="@")
        return response

    def of_a_user(view):
        """A route that only a user who exists may call."""

        @functools.wraps(view)
        def checked(**values):
            if g.user is None:
                return _error("no_user", 403)
            return view(**values)

        return checked

    def secret_answer(body: dict, status: int = 200):
        """An answer that holds a token in clear: never cached."""
        response = jsonify(body)
        response.headers["Cache-Control"] = "no-store"
        return response, status

    def ask_entry(path: str, body: dict):
        """Send a link to the entry for the signed-in user and turn its answer into the one of this service."""
        try:
            response = http.post(
                config.entry_url + path,
                json={**body, "user_id": g.user.id},
                headers={"X-LinkCast-Backend": token(f"linkcast-entry-{config.environment}")},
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

    @app.get("/user")
    def read_user():
        return jsonify(user="exists" if g.user else "none")

    @app.post("/user")
    def create_user():
        if g.user is not None:
            return _error("exists", 409)
        tokens = {kind: users.new_token() for kind in users.KINDS}
        hashes = {f"{kind}_token": users.hash_token(value) for kind, value in tokens.items()}
        now = datetime.now(timezone.utc)
        try:
            welcome.create_user(
                database, feed_bucket, config.environment, g.address, hashes, config.page_url, now
            )
        except google_exceptions.Conflict:  # of two creations one wins
            return _error("exists", 409)
        return secret_answer(tokens, 201)

    @app.post("/user/tokens/<any(feed, sending):kind>")
    @of_a_user
    def regenerate(kind: str):
        try:
            value = users.replace_token(database, g.user, kind)
        except users.EntryChanged:
            return _error("changed", 409)
        return secret_answer({"token": value})

    # The texts of the sections (#305): the functional parts only, of the signed-in user only.
    @app.get("/sections")
    @of_a_user
    def read_sections():
        texts = sections.texts_for(database, g.user.id)
        return jsonify(
            sections=[{"name": name, **item, "maximum": sections.MAXIMA[name]} for name, item in texts.items()]
        )

    @app.post("/sections/<name>")
    @of_a_user
    def save_section(name: str):
        if name not in sections.FIELDS:
            return _error("not_found", 404)
        body = request.get_json(silent=True)
        text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(text, str):
            return _error("invalid", 400)
        if code := sections.refusal(text):
            return _error(code, 400)
        sections.save(database, g.user.id, name, text)
        return jsonify(text=text, customized=True)

    @app.post("/sections/<name>/restore")
    @of_a_user
    def restore_section(name: str):
        if name not in sections.FIELDS:
            return _error("not_found", 404)
        sections.restore(database, g.user.id, name)
        return jsonify(text=sections.FUNCTIONAL[name], customized=False)

    @app.get("/links")
    @of_a_user
    def list_links():
        user = g.user
        number, pages, running, rows = links.page(request.args.get("page", 1, type=int), user.email)
        limit = users.daily_limit(user.data, config.daily_limit)
        return jsonify(page=number, pages=pages, daily_limit=limit, in_progress=running, links=rows)

    @app.post("/links")
    @of_a_user
    def add():
        body = request.get_json(silent=True)
        url = body.get("url") if isinstance(body, dict) else None
        return ask_entry("/links", {"url": url})

    @app.post("/links/<link_id>/retry")
    @of_a_user
    def retry(link_id: str):
        snapshot = links.get(link_id, g.user.email)
        if snapshot is None:
            return _error("not_found", 404)
        if state(snapshot.to_dict(), datetime.now(timezone.utc))[0] != "failed":
            return _error("not_failed", 409)
        return ask_entry("/retry", {"link_id": link_id, "update_time": snapshot.update_time.rfc3339()})

    @app.delete("/links/<link_id>")
    @of_a_user
    def delete(link_id: str):
        try:
            snapshot = links.get(link_id, g.user.email)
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
    @of_a_user
    def play(link_id: str):
        # The link first: a link of another user is as one that does not exist.
        size = audio.get_size(link_id) if links.get(link_id, g.user.email) else None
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

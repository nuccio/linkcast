"""``linkcast-ui-<env>``: the page, its texts and its forms, behind IAP.

Run with gunicorn `linkcast.ui.frontend.app:create_app()`. It holds no data:
everything goes through the private backend, called with an ID token. Adding,
retrying and deleting are accepted only from the page itself. Every text comes
from ``languages/<UI_LANGUAGE>.json``; a text missing there is shown in English.
"""

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from flask import Response, redirect, render_template, request, url_for

from linkcast.ui.web import guarded, logger, new_app

ROME = ZoneInfo("Europe/Rome")
LANGUAGES = Path(__file__).parent / "languages"
LINK_ID = re.compile(r"\d{8}-\d{6}-[a-z0-9]{6}")
# The check of the entry on the url.
WEB_ADDRESS = re.compile(r"https?://[^\s/]+\S*")
METADATA = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity"
CHUNK_SIZE = 1024 * 1024
# The message codes a redirect may carry, each with whether it reports a failure.
MESSAGES = {
    "added": False, "invalid_url": True, "daily_limit": True, "unavailable": True,
    "retried": False, "retry_daily_limit": True, "not_failed": True, "not_found": True, "retry_unavailable": True,
    "deleted": False, "in_progress": True, "changed": True, "incomplete": True, "delete_unavailable": True,
}


@dataclass(frozen=True)
class Config:
    api_url: str
    environment: str
    language: str = "en"

    @classmethod
    def from_env(cls, environ=None) -> "Config":
        environ = os.environ if environ is None else environ
        api_url, environment = environ.get("API_URL", "").rstrip("/"), environ.get("ENVIRONMENT", "")
        if not api_url or environment not in ("dev", "prod"):
            raise RuntimeError("API_URL and ENVIRONMENT (dev or prod) are required")
        return cls(api_url, environment, environ.get("UI_LANGUAGE") or "en")


def load_texts(language: str, folder: Path = LANGUAGES) -> dict[str, str]:
    """The texts of a language over the English ones."""
    texts = json.loads((folder / "en.json").read_text(encoding="utf-8"))
    path = folder / f"{language}.json"
    if language != "en" and path.is_file():
        texts.update(json.loads(path.read_text(encoding="utf-8")))
    return texts


def metadata_token(audience: str) -> str:
    """An ID token of the service account, for calling the backend."""
    response = httpx.get(METADATA, params={"audience": audience}, headers={"Metadata-Flavor": "Google"}, timeout=10)
    response.raise_for_status()
    return response.text


def _clock(seconds: int) -> str:
    return f"{seconds // 60}:{seconds % 60:02}"


def _date(value: str, texts: dict) -> str:
    at = datetime.fromisoformat(value).astimezone(ROME)
    return texts["date"].format(
        day=at.day, month=texts.get(f"month.{at.month}", at.month), hour=at.hour, minute=f"{at.minute:02}"
    )


def prefilled(value: str) -> str:
    """The address a bookmark put in the URL of the page; empty when it is not a web address."""
    value = value.strip()
    return value if WEB_ADDRESS.fullmatch(value) else ""


def view(link: dict, texts: dict) -> dict:
    """One row as the template shows it."""
    url, title, status = link["url"], link["title"], link["status"]
    web = bool(re.match(r"https?://", url))
    ended = link["added"] if status == "in_progress" else link["updated"]
    values = {
        "date": _date(ended, texts),
        "stage": texts.get(f"stage.{link['stage']}", link["stage"]),
        "reason": link["reason"] or "",
        "duration": _clock(link["duration"]) if link["duration"] else "",
    }
    key = status
    if status == "processed" and link["duration"]:
        key = "duration"
    if link["stopped"]:
        key = "stopped"
    return {
        "id": link["id"],
        "status": status,
        "href": url if web else "",
        "source": link["source"] if title else None,
        "title": title,
        "address": re.sub(r"^https?://", "", url),
        "line": texts[f"row.{key}"].format(**values),
        "duration": link["duration"] or 0,
        "clock": values["duration"] or "0:00",
    }


def create_app(config: Config | None = None, http: httpx.Client | None = None, token=metadata_token):
    """The application; the tests inject a fake backend and token."""
    config = config or Config.from_env()
    http = http or httpx.Client(timeout=60)
    texts = load_texts(config.language)

    app = new_app(__name__, lambda: ("Error\n", 500))

    def call(method: str, path: str, stream: bool = False, headers=None, **options):
        """A call to the backend; None when it does not answer."""
        try:
            headers = {**(headers or {}), "Authorization": f"Bearer {token(config.api_url)}"}
            built = http.build_request(method, config.api_url + path, headers=headers, **options)
            return http.send(built, stream=stream)
        except httpx.HTTPError as exc:
            logger.error("backend call failed exception=%s", type(exc).__name__)
            return None

    def code_of(response, known: dict[str, str], otherwise: str) -> str:
        """The message code of an answer of the backend."""
        try:
            return known[response.json()["error"]]
        except (AttributeError, ValueError, KeyError, TypeError):
            return otherwise

    def back(code: str) -> Response:
        page = request.form.get("page", 1, type=int)
        return redirect(url_for("index", page=page, msg=code), code=303)

    @app.before_request
    def only_from_the_page():
        # The browser sets this header and another site cannot forge it.
        if request.method == "POST" and request.headers.get("Sec-Fetch-Site") != "same-origin":
            return Response("Forbidden\n", status=403, mimetype="text/plain")

    @app.get("/")
    def index():
        response = call("GET", "/links", params={"page": request.args.get("page", 1, type=int)})
        listing = None
        if response is not None and response.status_code == 200:
            listing = response.json()
        code = request.args.get("msg")
        message = None
        if code in MESSAGES:
            key = f"msg.{code}"
            if not listing and "{limit}" in texts[key]:
                key += "_no_limit"
            message = texts[key].format(limit=listing["daily_limit"] if listing else "")
        rows = [view(link, texts) for link in listing["links"]] if listing else []
        running = [view(link, texts) for link in listing.get("in_progress", [])] if listing else []
        body = render_template(
            "index.html", t=texts, environment=config.environment, listing=listing, rows=rows,
            running=running, message=message, failure=MESSAGES.get(code, False),
            address=prefilled(request.args.get("url", "")),
        )
        # No other site may show the page in a frame.
        headers = {"Cache-Control": "no-store", "Content-Security-Policy": "frame-ancestors 'none'"}
        return Response(body, headers=headers)

    @app.post("/links")
    def add():
        response = call("POST", "/links", json={"url": request.form.get("url", "").strip()})
        if response is not None and response.status_code == 202:
            return back("added")
        known = {"invalid_url": "invalid_url", "daily_limit": "daily_limit"}
        return back(code_of(response, known, "unavailable"))

    @app.post("/links/<link_id>/retry")
    def retry(link_id: str):
        if not LINK_ID.fullmatch(link_id):
            return back("not_found")
        response = call("POST", f"/links/{link_id}/retry")
        if response is not None and response.status_code == 202:
            return back("retried")
        known = {"daily_limit": "retry_daily_limit", "not_failed": "not_failed", "not_found": "not_found"}
        return back(code_of(response, known, "retry_unavailable"))

    @app.post("/links/<link_id>/delete")
    def delete(link_id: str):
        if not LINK_ID.fullmatch(link_id):
            return back("deleted")
        response = call("DELETE", f"/links/{link_id}")
        if response is not None and response.status_code == 204:
            return back("deleted")
        known = {"in_progress": "in_progress", "changed": "changed", "incomplete": "incomplete"}
        return back(code_of(response, known, "delete_unavailable"))

    @app.get("/links/<link_id>/audio")
    def audio(link_id: str):
        if not LINK_ID.fullmatch(link_id):
            return Response(status=404)
        wanted = request.headers.get("Range")
        upstream = call("GET", f"/links/{link_id}/audio", stream=True, headers={"Range": wanted} if wanted else {})
        if upstream is None:
            return Response(status=503)
        if upstream.status_code not in (200, 206):
            upstream.close()
            status = upstream.status_code if upstream.status_code in (404, 416) else 503
            return Response(status=status)
        names = ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges")
        headers = {name: upstream.headers[name] for name in names if name in upstream.headers}
        # The server never starts the generator of a HEAD, so it would not close.
        if request.method == "HEAD":
            upstream.close()
            return Response(status=upstream.status_code, headers=headers)

        def pieces():
            try:
                yield from upstream.iter_bytes(CHUNK_SIZE)
            finally:
                upstream.close()

        return Response(guarded(pieces()), status=upstream.status_code, headers=headers, direct_passthrough=True)

    return app

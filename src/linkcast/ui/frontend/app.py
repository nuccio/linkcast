"""``linkcast-ui-<env>``: the pages, their texts and forms, behind IAP.

Run with gunicorn `linkcast.ui.frontend.app:create_app()`. It holds no data:
everything goes through the private backend, called with an ID token. It forwards
IAP's assertion in ``X-LinkCast-Identity`` and decides nothing from it: the
backend does (#262). The menu of every page shows the address the backend
names in its answer (``X-LinkCast-Address``), and "Switch account", which IAP
answers (#354). "Connections" (``/connections``) always arrives masked; only
the answer to a ``POST`` holds a new token. "Customize" (``/customize``) shows
the text of each part of an episode and saves or restores one at a time (#305). ``/extension.zip`` is
``chrome-extension/`` of the same commit. Every ``POST`` is accepted only from the
page itself. Every text comes from ``languages/<UI_LANGUAGE>.json``; a text
missing there is shown in English.
"""

import io
import json
import os
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import httpx
from flask import Response, g, redirect, render_template, request, url_for

from linkcast.pipeline import sections
from linkcast.ui.web import guarded, logger, metadata_token, new_app

ROME = ZoneInfo("Europe/Rome")
LANGUAGES = Path(__file__).parent / "languages"
# In the image as in the repository: the folder at the root.
EXTENSION = Path(__file__).resolve().parents[4] / "chrome-extension"
# No cache, and no other site may show a page in a frame.
PAGE_HEADERS = {"Cache-Control": "no-store", "Content-Security-Policy": "frame-ancestors 'none'"}
MASKED = "******"
LINK_ID = re.compile(r"\d{8}-\d{6}-[a-z0-9]{6}")
# The check of the entry on the url.
WEB_ADDRESS = re.compile(r"https?://[^\s/]+\S*")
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
    feed_url: str
    entry_url: str
    language: str = "en"

    @classmethod
    def from_env(cls, environ=None) -> "Config":
        environ = os.environ if environ is None else environ
        urls = {name: environ.get(name, "").rstrip("/") for name in ("API_URL", "FEED_URL", "ENTRY_URL")}
        missing = [name for name, value in urls.items() if not value]
        environment = environ.get("ENVIRONMENT", "")
        if missing or environment not in ("dev", "prod"):
            raise RuntimeError(f"ENVIRONMENT (dev or prod) is required, and {', '.join(missing) or 'the addresses'}")
        return cls(urls["API_URL"], environment, urls["FEED_URL"], urls["ENTRY_URL"],
                   environ.get("UI_LANGUAGE") or "en")


def load_texts(language: str, folder: Path = LANGUAGES) -> dict[str, str]:
    """The texts of a language over the English ones."""
    texts = json.loads((folder / "en.json").read_text(encoding="utf-8"))
    path = folder / f"{language}.json"
    if language != "en" and path.is_file():
        texts.update(json.loads(path.read_text(encoding="utf-8")))
    return texts


def _clock(seconds: int) -> str:
    return f"{seconds // 60}:{seconds % 60:02}"


def _size(value: int) -> str:
    """Bytes in KB, or in MB from 1 MB, with one decimal; 1 KB is 1000 bytes."""
    tenths, unit = (value + 50) // 100, "KB"
    # What would read 1000.0 KB is 1.0 MB.
    if tenths >= 10_000:
        tenths, unit = (value + 50_000) // 100_000, "MB"
    return f"{tenths // 10}.{tenths % 10} {unit}"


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
    # An older backend sends no sizes.
    sizes = link.get("sizes") or {}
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
        "sizes": [
            {"name": texts[f"size.{key}"], "value": _size(sizes[key])}
            for key in ("article", "rewrite", "mp3") if sizes.get(key)
        ],
    }


def zipped(folder: Path) -> bytes:
    """The files of the extension, in a folder of the same name."""
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                archive.write(path, f"{folder.name}/{path.relative_to(folder).as_posix()}")
    return content.getvalue()


def create_app(config: Config | None = None, http: httpx.Client | None = None, token=metadata_token):
    """The application; the tests inject a fake backend and token."""
    config = config or Config.from_env()
    http = http or httpx.Client(timeout=60)
    texts = load_texts(config.language)
    extension_zip = zipped(EXTENSION)

    app = new_app(__name__, lambda: ("Error\n", 500))

    def call(method: str, path: str, stream: bool = False, headers=None, **options):
        """A call to the backend; None when it does not answer."""
        try:
            headers = {**(headers or {}), "Authorization": f"Bearer {token(config.api_url)}"}
            # Only IAP's own header: the browser cannot choose who it is.
            assertion = request.headers.get("x-goog-iap-jwt-assertion")
            if assertion:
                headers["X-LinkCast-Identity"] = assertion
            built = http.build_request(method, config.api_url + path, headers=headers, **options)
            response = http.send(built, stream=stream)
            # For the menu only: the page decides nothing from it.
            if address := response.headers.get("X-LinkCast-Address"):
                g.account = unquote(address)
            return response
        except httpx.HTTPError as exc:
            logger.error("backend call failed exception=%s", type(exc).__name__)
            return None

    def code_of(response, known: dict[str, str], otherwise: str) -> str:
        """The message code of an answer of the backend."""
        try:
            return known[response.json()["error"]]
        except (AttributeError, ValueError, KeyError, TypeError):
            return otherwise

    def html(template: str, status: int = 200, **values) -> Response:
        body = render_template(
            template, t=texts, environment=config.environment, account=g.get("account", ""), **values
        )
        return Response(body, status=status, headers=PAGE_HEADERS)

    def refused(response):
        """The page for an account that gets no data, or None."""
        if response is not None and response.status_code == 401:
            return html("notice.html", 401, text=texts["sign_in_failed"])
        if response is not None and response.status_code == 403 and code_of(response, {"revoked": "revoked"}, ""):
            return html("notice.html", 403, text=texts["closed"])
        return None

    def feed_address(token_: str) -> str:
        return f"{config.feed_url}/feed/{token_}/feed.xml"

    def answer(body: dict, status: int) -> Response:
        response = app.json.response(body)
        response.status_code = status
        response.headers["Cache-Control"] = "no-store"
        return response

    def new_values(response, expected: int, build) -> Response:
        """The answer of a ``POST`` of "Connections": the new values, or the error of the backend."""
        if response is not None and response.status_code == expected:
            return answer(build(response.json()), expected)
        status = response.status_code if response is not None else 503
        if status not in (401, 403, 409):
            status = 503
        return answer({"error": "failed"}, status)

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
        if page := refused(response):
            return page
        if response is not None and response.status_code == 403 and code_of(response, {"no_user": "new"}, ""):
            return redirect(url_for("connections"))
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
        return html(
            "index.html", listing=listing, rows=rows, running=running, message=message,
            failure=MESSAGES.get(code, False), address=prefilled(request.args.get("url", "")),
        )

    @app.get("/connections")
    def connections():
        response = call("GET", "/user")
        if page := refused(response):
            return page
        if response is None or response.status_code != 200:
            return html("connections.html", unavailable=True, welcome=False)
        return html(
            "connections.html", unavailable=False, welcome=response.json()["user"] == "none",
            masked_feed=feed_address(MASKED), entry_url=config.entry_url,
        )

    @app.post("/connections/start")
    def start():
        build = lambda body: {"feed": feed_address(body["feed"]), "sending": body["sending"]}  # noqa: E731
        return new_values(call("POST", "/user"), 201, build)

    @app.post("/connections/<any(feed, sending):kind>")
    def regenerate(kind: str):
        build = lambda body: {"value": feed_address(body["token"]) if kind == "feed" else body["token"]}  # noqa: E731
        return new_values(call("POST", f"/user/tokens/{kind}"), 200, build)

    @app.get("/customize")
    def customize():
        response = call("GET", "/sections")
        if page := refused(response):
            return page
        if response is not None and response.status_code == 403 and code_of(response, {"no_user": "new"}, ""):
            return redirect(url_for("connections"))
        parts = response.json()["sections"] if response is not None and response.status_code == 200 else None
        return html("customize.html", parts=parts)

    def changed(response) -> Response:
        """The answer of a ``POST`` of "Customize": the text now in use, or why it was not changed."""
        if response is not None and response.status_code == 200:
            return answer(response.json(), 200)
        status = response.status_code if response is not None else 503
        if status == 400:
            code = code_of(response, {"empty": "empty", "too_long": "too_long"}, "failed")
            return answer({"error": code}, 400)
        return answer({"error": "failed"}, status if status in (401, 403) else 503)

    # The name goes into the address of the backend: only a known one does.
    @app.post("/customize/<name>")
    def save_section(name: str):
        if name not in sections.FIELDS:
            return answer({"error": "failed"}, 404)
        body = request.get_json(silent=True)
        text = body.get("text") if isinstance(body, dict) else None
        return changed(call("POST", f"/sections/{name}", json={"text": text}))

    @app.post("/customize/<name>/restore")
    def restore_section(name: str):
        if name not in sections.FIELDS:
            return answer({"error": "failed"}, 404)
        return changed(call("POST", f"/sections/{name}/restore"))

    @app.get("/extension.zip")
    def extension():
        headers = {"Content-Disposition": 'attachment; filename="linkcast-extension.zip"', "Cache-Control": "no-store"}
        return Response(extension_zip, mimetype="application/zip", headers=headers)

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

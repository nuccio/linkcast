"""The feed step: publishes the episode in the bucket the feed service lists.

Run with gunicorn `linkcast.pipeline.feed:create_app()`. The input is the MP3
of the mp3 step; the output file holds the name of the published object. The
episode carries, as custom metadata, the original title of the article, the
second line of the extraction output, as ``title`` (#156; with no title, the URL
of the article) and, since #159, ``source`` (the site name file of the
extraction, else the host of the URL without ``www.``), ``abstract`` (the file
of the abstract step, else the brief) and ``url``. The feed service builds the
title and the notes from them. Each value is cut by bytes so that the metadata
stays well below the 8 KiB limit of Cloud Storage; a URL that is too long is
left out, never cut.
"""

import os
from urllib.parse import urlsplit

from google.api_core import exceptions as google_exceptions

from linkcast.pipeline.step import StepError, api_error
from linkcast.pipeline.step import create_app as _create_app

STEP = "feed"
# Custom metadata of an object is at most 8 KiB: every value is cut well below it.
MAX_TITLE_CHARS = 500
MAX_TITLE_BYTES = 2000
MAX_SOURCE_BYTES = 200
MAX_ABSTRACT_BYTES = 1500
MAX_URL_BYTES = 2000


def cut_bytes(text: str, limit: int) -> str:
    """The text cut to at most ``limit`` UTF-8 bytes, on a character boundary."""
    return text.encode("utf-8")[:limit].decode("utf-8", errors="ignore")


def read_text(ctx, name: str) -> str | None:
    """The text of an object of the pipeline bucket, or None when it does not exist."""
    blob = ctx.bucket.blob(name)
    try:
        if not blob.exists():
            return None
        return blob.download_as_bytes().decode("utf-8", errors="replace")
    except google_exceptions.GoogleAPICallError as exc:
        raise api_error(exc, "pipeline output") from None


def episode_title(ctx) -> str:
    """The title extracted from the page, as it is, or the URL when there is none."""
    content = read_text(ctx, f"{ctx.environment}/extraction/{ctx.link_id}.txt")
    if content is None:
        return cut_bytes(ctx.url[:MAX_TITLE_CHARS], MAX_TITLE_BYTES)
    lines = content.split("\n", 2)
    title = lines[1].strip() if len(lines) > 1 else ""
    return cut_bytes((title or ctx.url)[:MAX_TITLE_CHARS], MAX_TITLE_BYTES)


def episode_source(ctx) -> str:
    """The site name found by the extraction, else the host of the URL without ``www.``."""
    site = read_text(ctx, f"{ctx.environment}/extraction/{ctx.link_id}.site.txt")
    name = " ".join((site or "").split())
    if not name:
        try:
            name = (urlsplit(ctx.url).hostname or "").removeprefix("www.")
        except ValueError:
            name = ""
    return cut_bytes(name, MAX_SOURCE_BYTES)


def episode_abstract(ctx) -> str:
    """The abstract of the abstract step when its file exists, else the brief."""
    text = read_text(ctx, f"{ctx.environment}/abstract/{ctx.link_id}.txt")
    if text is None:
        text = ctx.brief
    return cut_bytes(" ".join(text.split()), MAX_ABSTRACT_BYTES)


def episode_metadata(ctx) -> dict[str, str]:
    """The custom metadata of the episode; a key with no value is left out."""
    metadata = {
        "title": episode_title(ctx),
        "source": episode_source(ctx),
        "abstract": episode_abstract(ctx),
        "url": ctx.url if len(ctx.url.encode("utf-8")) <= MAX_URL_BYTES else "",
    }
    return {key: value for key, value in metadata.items() if value or key == "title"}


def run(ctx, feed_bucket) -> bytes:
    """Copy the episode to ``<environment>/<link id>.mp3`` and return that name."""
    data = ctx.read_input()
    metadata = episode_metadata(ctx)
    name = f"{ctx.environment}/{ctx.link_id}.mp3"
    try:
        blob = feed_bucket.blob(name)
        blob.metadata = metadata
        blob.upload_from_string(data, content_type="audio/mpeg")
    except google_exceptions.GoogleAPICallError as exc:
        raise api_error(exc, "feed bucket") from None
    return name.encode("utf-8")


def create_app(bucket=None, feed_bucket=None):
    mocked = STEP in [n for n in os.environ.get("MOCK_STEPS", "").split(",") if n]
    if not mocked:
        if not os.environ.get("FEED_BUCKET"):
            raise RuntimeError("missing environment variables: FEED_BUCKET")
        if feed_bucket is None:
            from google.cloud import storage

            feed_bucket = storage.Client().bucket(os.environ["FEED_BUCKET"])
    return _create_app(STEP, bucket, run=lambda ctx: run(ctx, feed_bucket))

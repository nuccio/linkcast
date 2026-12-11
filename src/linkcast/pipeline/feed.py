"""The feed step: publishes the episode in the bucket the feed service lists.

Run with gunicorn `linkcast.pipeline.feed:create_app()`. The input is the MP3
of the mp3 step; the output file holds the name of the published object. The
episode carries the original title of the article, the second line of the
extraction output, as the custom metadata ``title`` (#156); with no title, the
URL of the article.
"""

import os

from google.api_core import exceptions as google_exceptions

from linkcast.pipeline.step import StepError, api_error
from linkcast.pipeline.step import create_app as _create_app

STEP = "feed"
# Custom metadata of an object is at most 8 KiB: a title is cut well below it.
MAX_TITLE_CHARS = 500


def episode_title(ctx) -> str:
    """The title extracted from the page, as it is, or the URL when there is none."""
    blob = ctx.bucket.blob(f"{ctx.environment}/extraction/{ctx.link_id}.txt")
    try:
        if not blob.exists():
            return ctx.url[:MAX_TITLE_CHARS]
        lines = blob.download_as_bytes().decode("utf-8", errors="replace").split("\n", 2)
    except google_exceptions.GoogleAPICallError as exc:
        raise api_error(exc, "extraction output") from None
    title = lines[1].strip() if len(lines) > 1 else ""
    return (title or ctx.url)[:MAX_TITLE_CHARS]


def run(ctx, feed_bucket) -> bytes:
    """Copy the episode to ``<environment>/<link id>.mp3`` and return that name."""
    data = ctx.read_input()
    title = episode_title(ctx)
    name = f"{ctx.environment}/{ctx.link_id}.mp3"
    try:
        blob = feed_bucket.blob(name)
        blob.metadata = {"title": title}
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

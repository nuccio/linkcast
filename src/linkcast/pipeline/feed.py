"""The feed step: publishes the episode in the bucket the feed service lists.

Run with gunicorn `linkcast.pipeline.feed:create_app()`. The input is the MP3
of the mp3 step; the output file holds the name of the published object.
"""

import os
import re

from google.api_core import exceptions as google_exceptions

from linkcast.pipeline.step import StepError, api_error
from linkcast.pipeline.step import create_app as _create_app

STEP = "feed"
PREFIX = re.compile(r"[A-Za-z0-9_-]+")


def run(ctx, feed_bucket, feed_prefix: str) -> bytes:
    """Copy the episode to ``<feed prefix>/<link id>.mp3`` and return that name."""
    data = ctx.read_input()
    name = f"{feed_prefix}/{ctx.link_id}.mp3"
    try:
        feed_bucket.blob(name).upload_from_string(data, content_type="audio/mpeg")
    except google_exceptions.GoogleAPICallError as exc:
        raise api_error(exc, "feed bucket") from None
    return name.encode("utf-8")


def create_app(bucket=None, feed_bucket=None):
    mocked = STEP in [n for n in os.environ.get("MOCK_STEPS", "").split(",") if n]
    prefix = ""
    if not mocked:
        missing = [n for n in ("FEED_BUCKET", "FEED_PREFIX") if not os.environ.get(n)]
        if missing:
            raise RuntimeError(f"missing environment variables: {', '.join(missing)}")
        prefix = os.environ["FEED_PREFIX"]
        if not PREFIX.fullmatch(prefix):
            raise RuntimeError("FEED_PREFIX must match [A-Za-z0-9_-]+")
        if feed_bucket is None:
            from google.cloud import storage

            feed_bucket = storage.Client().bucket(os.environ["FEED_BUCKET"])
    return _create_app(
        STEP, bucket, run=lambda ctx: run(ctx, feed_bucket, prefix)
    )

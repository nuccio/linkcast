"""The feed step: publishes the episode in the bucket the feed service lists.

Run with gunicorn `linkcast.pipeline.feed:create_app()`. The input is the MP3
of the mp3 step; the output file holds the name of the published object.
"""

import os

from google.api_core import exceptions as google_exceptions

from linkcast.pipeline.step import StepError, api_error
from linkcast.pipeline.step import create_app as _create_app

STEP = "feed"


def run(ctx, feed_bucket) -> bytes:
    """Copy the episode to ``<environment>/<link id>.mp3`` and return that name."""
    data = ctx.read_input()
    name = f"{ctx.environment}/{ctx.link_id}.mp3"
    try:
        feed_bucket.blob(name).upload_from_string(data, content_type="audio/mpeg")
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

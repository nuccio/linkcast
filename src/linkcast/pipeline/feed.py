"""The feed step (a mock in the skeleton). Run with gunicorn `linkcast.pipeline.feed:create_app()`."""

from linkcast.pipeline.step import create_app as _create_app

STEP = "feed"


def create_app(bucket=None):
    return _create_app(STEP, bucket)

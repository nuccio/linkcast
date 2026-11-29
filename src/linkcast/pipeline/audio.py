"""The audio step (a mock in the skeleton). Run with gunicorn `linkcast.pipeline.audio:create_app()`."""

from linkcast.pipeline.step import create_app as _create_app

STEP = "audio"


def create_app(bucket=None):
    return _create_app(STEP, bucket)

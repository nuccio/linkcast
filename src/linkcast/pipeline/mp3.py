"""The mp3 step (a mock in the skeleton). Run with gunicorn `linkcast.pipeline.mp3:create_app()`."""

from linkcast.pipeline.step import create_app as _create_app

STEP = "mp3"


def create_app(bucket=None):
    return _create_app(STEP, bucket)

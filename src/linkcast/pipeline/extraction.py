"""The extraction step (a mock in the skeleton). Run with gunicorn `linkcast.pipeline.extraction:create_app()`."""

from linkcast.pipeline.step import create_app as _create_app

STEP = "extraction"


def create_app(bucket=None):
    return _create_app(STEP, bucket)

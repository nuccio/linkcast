"""What the two services share: the log of a request and of an error.

A log line holds the route pattern, the status and the size, never an address
of an article, a title, a text or the message of an exception.
"""

import logging
import sys

from flask import Flask, Response, request
from werkzeug.exceptions import HTTPException

logger = logging.getLogger("linkcast.ui")


class App(Flask):
    """Flask whose own error log holds the type of the exception only."""

    def log_exception(self, exc_info):
        logger.error("error exception=%s", exc_info[0].__name__)


def guarded(chunks):
    """Yield the chunks; if reading fails, log the type and stop."""
    try:
        yield from chunks
    except Exception as error:
        logger.error("error exception=%s", type(error).__name__)


def new_app(name: str, on_error, **options) -> Flask:
    """A Flask app with the request log; ``on_error()`` answers an unexpected exception."""
    if not logger.handlers and not logging.getLogger().handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    app = App(name, **options)

    @app.errorhandler(Exception)
    def failed(error):
        if isinstance(error, HTTPException):
            return error
        logger.error("error exception=%s", type(error).__name__)
        return on_error()

    @app.after_request
    def log_request(response: Response) -> Response:
        route = request.url_rule.rule if request.url_rule else "other"
        size = response.headers.get("Content-Length", "-")
        logger.info("request method=%s route=%s status=%d size=%s", request.method, route, response.status_code, size)
        return response

    return app

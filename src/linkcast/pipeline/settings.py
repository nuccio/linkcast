"""The run-time settings of the Gemini steps: ``settings/<environment>`` in Firestore.

The abstract step (``abstract_model``) and the rewrite step (``rewrite_model``)
read their model here on every call; the default is the ``config/<env>.env``
variable the service was deployed with.
"""

import logging
import re

from linkcast.pipeline.step import TRANSIENT, api_error

SETTINGS = "settings"
MODEL_ID = re.compile(r"[a-z0-9][a-z0-9.-]{0,63}")
logger = logging.getLogger(__name__)


def read_model(db, environment: str, default: str, field: str) -> str:
    """The model in ``field`` of ``settings/<environment>``, or the default when it is not set or not valid."""
    try:
        snapshot = db.collection(SETTINGS).document(environment).get()
        value = (snapshot.to_dict() or {}).get(field) if snapshot.exists else None
    except TRANSIENT as exc:
        raise api_error(exc, "settings") from None
    except Exception as exc:  # noqa: BLE001 - the setting is optional: the default is safe
        logger.warning("settings unreadable (%s)", type(exc).__name__)
        return default
    if isinstance(value, str) and MODEL_ID.fullmatch(value):
        return value
    return default

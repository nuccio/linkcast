"""The links of one user in one environment: the list, the state of a row, the deletion.

The list is read from Firestore alone. This module creates and updates no
document: it only deletes one, after its files.
"""

from datetime import datetime, timedelta, timezone

from google.api_core import exceptions as google_exceptions
from google.cloud.firestore_v1.base_query import FieldFilter

from linkcast.pipeline.step import LINK_ID

PER_PAGE = 10
# A live run updates its document at least every ten minutes or so (one attempt
# of a step lasts at most 540 seconds): with no update for this long, it died.
STOPPED_AFTER = timedelta(hours=1)
# The folders of the pipeline bucket that hold files of a link.
FOLDERS = ("request", "extraction", "rewrite", "audio", "mp3", "feed", "outcome")


def state(data: dict, now: datetime) -> tuple[str, bool]:
    """The status of a row and whether its run stopped without a result."""
    status = data.get("status")
    if status in ("processed", "failed", "rejected"):
        return status, False
    if now - data["updated"] > STOPPED_AFTER:
        return "failed", True
    return "in_progress", False


def _time(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _size(value) -> int | None:
    """A recorded size in bytes; None when missing, zero or not a number."""
    # isdigit alone also accepts characters such as superscripts, which int refuses.
    text = str(value or "")
    return (int(text) or None) if text.isascii() and text.isdigit() else None


def row(link_id: str, data: dict, now: datetime) -> dict:
    status, stopped = state(data, now)
    metadata = data.get("metadata") or {}
    duration = metadata.get("duration") or ""
    error = (data.get("error") or {}) if status in ("failed", "rejected") and not stopped else {}
    return {
        "id": link_id,
        "url": data.get("url", ""),
        "title": metadata.get("title") or None,
        "source": metadata.get("source") or None,
        "status": status,
        "stopped": stopped,
        "stage": data.get("stage"),
        "reason": error.get("reason"),
        "added": _time(data["created"]),
        "updated": _time(data["updated"]),
        "duration": int(duration) if duration.isdigit() else None,
        "sizes": {name: _size(metadata.get(f"{name}_bytes")) for name in ("article", "rewrite", "mp3")},
    }


class Links:
    """``client`` is a Firestore client, the two buckets are Cloud Storage buckets."""

    def __init__(self, client, pipeline_bucket, feed_bucket, environment: str):
        self._links = client.collection("links")
        self._client = client
        self._pipeline = pipeline_bucket
        self._feed = feed_bucket
        self._environment = environment

    def page(self, number: int, user: str) -> tuple[int, int, list[dict], list[dict]]:
        """Page ``number`` of the list of ``user``: the page shown, the pages, in progress, the rows.

        Both lists are newest first. The links in progress are all returned, and
        are not in the pages. A page past the end is the last one.

        Ids start with date and time and Firestore returns them in ascending
        order with its automatic index, so the page is counted from the end.
        """
        now = datetime.now(timezone.utc)
        running = self._running(now, user)
        # Two equalities and the order by id: no composite index.
        query = self._links.where(filter=FieldFilter("environment", "==", self._environment))
        query = query.where(filter=FieldFilter("user", "==", user))
        total = int(query.count().get()[0][0].value) - len(running)
        pages = max(1, -(-total // PER_PAGE))
        number = min(max(number, 1), pages)
        end = total - (number - 1) * PER_PAGE
        start = max(end - PER_PAGE, 0)
        in_progress = [row(i, running[i], now) for i in sorted(running, reverse=True)]
        if end <= start:
            return number, pages, in_progress, []
        # ``start`` counts from the oldest document, the running ones included:
        # with as many documents more, the window always holds the whole page.
        window = list(query.offset(start).limit(end - start + len(running)).stream())
        # The running links older than the window moved it that much forward.
        skipped = sum(i < window[0].id for i in running) if window else 0
        listed = [s for s in window if s.id not in running][skipped : skipped + end - start]
        rows = [row(s.id, s.to_dict(), now) for s in listed]
        return number, pages, in_progress, rows[::-1]

    def _running(self, now: datetime, user: str) -> dict[str, dict]:
        """The links of the user in progress in the environment, by id."""
        # One field alone needs no composite index: environment and user are checked here.
        query = self._links.where(filter=FieldFilter("status", "in", ["pending", "running"]))
        found = ((s.id, s.to_dict()) for s in query.stream())
        return {
            i: data for i, data in found
            if data.get("environment") == self._environment
            and data.get("user") == user
            and state(data, now)[0] == "in_progress"
        }

    def get(self, link_id: str, user: str):
        """The snapshot of a link of this user in this environment, or None."""
        if not LINK_ID.fullmatch(link_id):
            return None
        snapshot = self._links.document(link_id).get()
        data = snapshot.to_dict() if snapshot.exists else {}
        if data.get("environment") != self._environment or data.get("user") != user:
            return None
        return snapshot

    def delete(self, snapshot) -> None:
        """Delete the files of a link, then its document if it has not changed.

        The episode leaves the feed first. A missing object is not an error, so
        a deletion that failed can be repeated. Raises ``FailedPrecondition``
        when the document changed after ``snapshot`` was read.
        """
        link_id, prefix = snapshot.id, f"{self._environment}/"
        # The id goes into object names: check it again, a dot closes the prefix.
        if not LINK_ID.fullmatch(link_id):
            raise ValueError("malformed link id")
        for extension in ("mp3", "vtt"):
            _delete(self._feed.blob(f"{prefix}{link_id}.{extension}"))
        for folder in FOLDERS:
            for blob in list(self._pipeline.list_blobs(prefix=f"{prefix}{folder}/{link_id}.")):
                _delete(blob)
        option = self._client.write_option(last_update_time=snapshot.update_time)
        snapshot.reference.delete(option=option)


def _delete(blob) -> None:
    try:
        blob.delete()
    except google_exceptions.NotFound:
        pass

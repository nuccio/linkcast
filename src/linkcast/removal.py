"""What ``linkcast-ctl user remove`` finds and deletes (#263, design #273).

The command itself, its confirmations and the access in IAP are in ``ctl.py``.
This module holds the limits of every deletion:

- a link is of a user when its document has their address and the environment.
  Its files are deleted by exact name in the folder of the environment, its
  history rows by environment and link id, as query parameters;
- counters and duplicate records are theirs when their id starts with the whole
  user id and ``-``;
- the texts of the sections are one document, ``section_texts/<user id>-default``.

An empty or malformed id raises ``BadId`` before it can widen a deletion. The
pipeline bucket, ``test-episode.mp3``, the cover, ``welcome/`` and
``settings/`` are never reached. Nothing here waits or prints an address or a token.
"""

from datetime import datetime

from google.api_core import exceptions as google_exceptions

from linkcast.pipeline import sections
from linkcast.pipeline.entry import users
from linkcast.pipeline.step import LINK_ID
from linkcast.ui.backend.links import state

ENVIRONMENTS = ("dev", "prod")
COUNTERS = ("daily_limits", "digest_links")
# The work of a removal, in order: what a stopped command names as done and as left.
STEPS = (
    "the user revoked",
    "the access in IAP removed",
    "files",
    "run history",
    "link documents",
    "counters and duplicate records",
    "the texts of the sections",
    "the entry of the user",
)


class BadId(Exception):
    pass


class TooRecent(Exception):
    pass


def steps_of(option: str, never_signed_in: bool) -> tuple[str, ...]:
    """The steps of one removal."""
    if never_signed_in:
        return STEPS[1:2]
    return STEPS if option == "all" else STEPS[:2]


def _check_user(environment: str, user_id: str) -> None:
    if (
        environment not in ENVIRONMENTS
        or not isinstance(user_id, str)
        or not users.USER_ID.fullmatch(user_id)
        or not user_id.startswith(f"{environment}-")
    ):
        raise BadId("the user id")


def _check_links(link_ids) -> list[str]:
    for link_id in link_ids:
        if not isinstance(link_id, str) or not LINK_ID.fullmatch(link_id):
            raise BadId("a link id")
    return sorted(link_ids)


def _table(project: str) -> str:
    return f"`{project}.linkcast.step_runs`"


def find(clients, environment: str, address: str) -> dict[str, dict]:
    """The links of this user by id: status and time of update alone, no URL and no brief."""
    if environment not in ENVIRONMENTS:
        raise BadId("the environment")
    if not address:
        raise BadId("the address")
    query = clients.firestore.collection("links")
    query = query.where(filter=clients.field_filter("environment", "==", environment))
    query = query.where(filter=clients.field_filter("user", "==", address))
    links = {s.id: s.to_dict() for s in query.select(["status", "updated"]).stream()}
    _check_links(links)
    return links


def in_progress(links: dict[str, dict], now: datetime) -> bool:
    """Whether a link is in progress by the rule of the page."""
    return any(state(data, now)[0] == "in_progress" for data in links.values())


def counts(clients, config, environment: str, user_id: str, links: dict[str, dict]) -> list[tuple[str, int]]:
    """How many links, files, history rows of these links and customized sections are stored."""
    _check_user(environment, user_id)
    link_ids = _check_links(links)
    bucket = clients.storage.bucket(config.feed_bucket)
    stored = {
        extension: sum(bucket.get_blob(f"{environment}/{link_id}.{extension}") is not None for link_id in link_ids)
        for extension in ("mp3", "vtt")
    }
    rows = 0
    if link_ids:
        answer = clients.query(
            f"SELECT COUNT(*) FROM {_table(config.project)} WHERE environment = @env AND link_id IN UNNEST(@links)",
            environment,
            links=link_ids,
        )
        rows = int(answer[0][0])
    return [
        ("links", len(link_ids)),
        ("episodes", stored["mp3"]),
        ("transcripts", stored["vtt"]),
        ("rows of the run history", rows),
        ("customized sections", sum(t["customized"] for t in sections.texts_for(clients.firestore, user_id).values())),
    ]


def delete_files(clients, bucket_name: str, environment: str, link_ids) -> None:
    """The episode and the transcript of each link, by exact name; a missing one is not an error."""
    bucket = clients.storage.bucket(bucket_name)
    for link_id in _check_links(link_ids):
        for extension in ("mp3", "vtt"):
            try:
                bucket.blob(f"{environment}/{link_id}.{extension}").delete()
            except google_exceptions.NotFound:
                pass


def delete_history(clients, project: str, environment: str, link_ids) -> None:
    """The rows of these links; ``TooRecent`` when BigQuery still refuses some."""
    link_ids = _check_links(link_ids)
    if not link_ids:
        return
    try:
        clients.query(
            f"DELETE FROM {_table(project)} WHERE environment = @env AND link_id IN UNNEST(@links)",
            environment,
            links=link_ids,
        )
    except Exception as error:  # noqa: BLE001 - the streaming buffer has no error class of its own
        if "streaming buffer" in str(error).lower():
            raise TooRecent from None
        raise


def delete_links(clients, link_ids) -> None:
    links = clients.firestore.collection("links")
    for link_id in _check_links(link_ids):
        links.document(link_id).delete()


def delete_counters(clients, environment: str, user_id: str) -> None:
    _check_user(environment, user_id)
    for name in COUNTERS:
        for reference in clients.firestore.collection(name).list_documents():
            if reference.id.startswith(f"{user_id}-"):
                reference.delete()


def delete_texts(clients, environment: str, user_id: str) -> None:
    """The texts of the sections of this user; none saved is not an error."""
    _check_user(environment, user_id)
    sections.delete(clients.firestore, user_id)


def what_stays(option: str, has_page: bool) -> str:
    """The end of a removal: what is still there, and for how long.

    ``option`` is the one of the command, or ``never signed in``.
    """
    if option == "never signed in":
        lines = []
    elif option == "access-only":
        lines = [
            "the links, episodes, transcripts, run history, counters and texts of the sections of the user, until "
            "`user remove --all`",
            "the entry of the user, revoked, with the address and no token",
            "the work files in the pipeline bucket: 30 days from their creation, then 7 days of soft delete",
        ]
    else:
        lines = [
            "work files in the pipeline bucket, with the texts of the sections used: 30 days from their creation, "
            "then 7 days of soft delete",
            "deleted episodes and transcripts, recoverable in Cloud Storage: 7 days",
            "deleted rows of the run history, recoverable in BigQuery: 7 days, then 7 more by Google's support",
            "history of the links deleted from the page (link ids, times, results; no address, no article): "
            "with no end",
            "the BigQuery job history of the deletion, with link ids: 180 days",
            "the runs of the workflow (user id, article address, brief): 90 days from their end",
            "Cloud Logging (run arguments, link ids, IP address and browser of the requests): 30 days",
            "old versions of the Firestore documents: 1 hour",
            "the emails sent and the episodes already downloaded",
        ]
    if has_page:
        lines.append("the audit log of the changes to the access in IAP, with the address: 400 days")
    heading = "Copies and logs that stay:" if option == "all" else "What stays:"
    return f"{heading}\n" + "\n".join(f"  - {line}" for line in lines)
